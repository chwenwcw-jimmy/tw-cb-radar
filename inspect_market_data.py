"""台股 2020–2026 資料樣態健檢工具（Data Profiling / EDA）

自動掃描 SQLite 資料庫（taiwan_market.db）或 CSV 資料夾，產出：
1. 各資料表總覽：筆數、欄位數、起訖日期、不重複交易日數、標的數
2. 交易日缺漏檢查：以 TAIEX（或全庫聯集交易日）為基準，找出缺漏的交易日
3. 欄位空值與零值統計：標出缺值比例與成交量／收盤價為 0 的異常筆數
4. 數值分布與斷層偵測：偵測單日漲跌幅超過 ±10.5%（常見為除權息、減資、分割未還原）
5. 期權專屬樣態：日盤／夜盤（trading_session）占比、合約月份分布、買賣權筆數
6. 匯出健檢報表 CSV（data_profile_overview.csv、data_profile_columns.csv）

執行方式：
    python inspect_market_data.py
    python inspect_market_data.py --db finmind_data/taiwan_market.db
    python inspect_market_data.py --csv-dir finmind_data
"""

from __future__ import annotations

import argparse
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd


def load_tables_from_sqlite(db_path: Path) -> dict[str, pd.DataFrame]:
    """讀取 SQLite 資料庫中的所有資料表。"""
    tables: dict[str, pd.DataFrame] = {}
    with sqlite3.connect(db_path) as conn:
        names = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
        ]
        for name in names:
            tables[name] = pd.read_sql_query(f'SELECT * FROM "{name}"', conn)
    return tables


def load_tables_from_csv_dir(csv_dir: Path) -> dict[str, pd.DataFrame]:
    """遞迴讀取資料夾中的所有 CSV 檔。"""
    tables: dict[str, pd.DataFrame] = {}
    for csv_path in sorted(csv_dir.rglob("*.csv")):
        rel = csv_path.relative_to(csv_dir).with_suffix("")
        name = str(rel).replace("/", "__").replace("\\", "__")
        try:
            tables[name] = pd.read_csv(csv_path, low_memory=False)
        except Exception as exc:
            print(f"⚠️ 無法讀取 {csv_path}：{exc}")
    return tables


def detect_id_column(df: pd.DataFrame) -> str | None:
    """自動辨識標的代碼欄位。"""
    for col in ("stock_id", "cb_id", "futures_id", "option_id", "code"):
        if col in df.columns:
            return col
    return None


def detect_price_column(df: pd.DataFrame) -> str | None:
    """自動辨識主要收盤價欄位。"""
    for col in ("close", "cb_effective_price", "price", "settlement_price"):
        if col in df.columns:
            return col
    return None


def get_benchmark_trading_dates(tables: dict[str, pd.DataFrame]) -> set[str]:
    """取得基準交易日集合（優先使用 TAIEX 日線，否則取所有含 date 欄位的聯集）。"""
    for key in ("index_daily_price", "index__TAIEX_price"):
        if key in tables and "date" in tables[key].columns:
            dates = set(tables[key]["date"].dropna().astype(str))
            if dates:
                return dates

    all_dates: set[str] = set()
    for df in tables.values():
        if "date" in df.columns:
            all_dates.update(df["date"].dropna().astype(str))
    return all_dates


def profile_tables(tables: dict[str, pd.DataFrame], out_dir: Path) -> None:
    if not tables:
        print("❌ 找不到任何可分析的資料表，請確認資料庫或 CSV 路徑。")
        return

    out_dir.mkdir(parents=True, exist_ok=True)
    bench_dates = get_benchmark_trading_dates(tables)
    overview_rows: list[dict[str, Any]] = []
    column_rows: list[dict[str, Any]] = []

    print("=" * 78)
    print(f"台股資料樣態健檢報告（共 {len(tables)} 張表，基準交易日：{len(bench_dates)} 天）")
    print("=" * 78)

    for name, df in tables.items():
        n_rows, n_cols = df.shape
        id_col = detect_id_column(df)
        price_col = detect_price_column(df)

        has_date = "date" in df.columns and n_rows > 0
        min_date = max_date = "-"
        unique_days = 0
        missing_days_count = 0
        sample_missing: list[str] = []

        if has_date:
            dates = df["date"].dropna().astype(str)
            if not dates.empty:
                min_date = dates.min()
                max_date = dates.max()
                date_set = set(dates)
                unique_days = len(date_set)
                # 只比對落在該表 [min_date, max_date] 區間內的基準交易日
                expected = {d for d in bench_dates if min_date <= d <= max_date}
                missing = sorted(expected - date_set)
                missing_days_count = len(missing)
                sample_missing = missing[:5]

        unique_ids = int(df[id_col].nunique()) if (id_col and n_rows > 0) else 0
        dup_rows = int(df.duplicated().sum()) if n_rows > 0 else 0

        # 單日漲跌幅異常跳動偵測（常見於未還原除權息、減資或資料異常）
        jump_count = 0
        if has_date and price_col and id_col and "contract_date" not in df.columns:
            tmp = df[[id_col, "date", price_col]].copy()
            tmp[price_col] = pd.to_numeric(tmp[price_col], errors="coerce")
            tmp = tmp.dropna(subset=[price_col]).sort_values([id_col, "date"])
            tmp = tmp[tmp[price_col] > 0]
            pct = tmp.groupby(id_col)[price_col].pct_change().abs()
            jump_count = int((pct > 0.105).sum())

        # 零收盤價筆數
        zero_price_count = 0
        if price_col and n_rows > 0:
            p_num = pd.to_numeric(df[price_col], errors="coerce")
            zero_price_count = int((p_num == 0).sum())

        # 期權專屬樣態
        session_note = ""
        if "trading_session" in df.columns and n_rows > 0:
            vc = df["trading_session"].value_counts(dropna=False).to_dict()
            session_note = ", ".join(f"{k}:{v}" for k, v in vc.items())

        overview_rows.append(
            {
                "table": name,
                "rows": n_rows,
                "cols": n_cols,
                "id_col": id_col or "-",
                "unique_ids": unique_ids,
                "min_date": min_date,
                "max_date": max_date,
                "unique_days": unique_days,
                "missing_bench_days": missing_days_count,
                "duplicate_rows": dup_rows,
                "zero_price_rows": zero_price_count,
                "price_jump_gt_10.5pct": jump_count,
                "trading_sessions": session_note,
            }
        )

        # 印出每張表的精簡摘要
        print(f"\n📊 [{name}]  {n_rows:,} 筆 × {n_cols} 欄 | 區間：{min_date} ~ {max_date}（{unique_days} 交易日）")
        if id_col:
            sample_ids = df[id_col].dropna().astype(str).unique()[:6].tolist()
            print(f"   標的欄位：{id_col}（共 {unique_ids} 個，範例：{sample_ids}）")
        if missing_days_count > 0:
            print(f"   ⚠️ 缺漏基準交易日：{missing_days_count} 天（前 5 筆：{sample_missing}）")
        if dup_rows > 0:
            print(f"   ⚠️ 完全重複列：{dup_rows} 筆")
        if zero_price_count > 0:
            print(f"   ⚠️ {price_col} 為 0：{zero_price_count} 筆（期權／可轉債無成交屬常見現象，分析前需濾除）")
        if jump_count > 0:
            print(f"   ⚠️ 單日漲跌幅超過 ±10.5%：{jump_count} 次（請確認是否為除權息、減資或分割）")
        if session_note:
            print(f"   🕒 交易時段分布：{session_note}")
        if "call_put" in df.columns and n_rows > 0:
            cp_vc = df["call_put"].value_counts(dropna=False).to_dict()
            print(f"   ⚖️ 買賣權分布：{cp_vc}")
        if "contract_date" in df.columns and n_rows > 0:
            n_contracts = df["contract_date"].nunique()
            print(f"   📅 合約月份數：{n_contracts} 個（範例：{sorted(df['contract_date'].dropna().astype(str).unique())[:5]}）")

        # 欄位層級健檢
        for col in df.columns:
            ser = df[col]
            null_cnt = int(ser.isna().sum())
            empty_str_cnt = int((ser.astype(str).str.strip() == "").sum()) if ser.dtype == object else 0
            missing_pct = round(((null_cnt + empty_str_cnt) / n_rows) * 100.0, 2) if n_rows > 0 else 0.0

            num_ser = pd.to_numeric(ser, errors="coerce")
            is_numeric = n_rows > 0 and num_ser.notna().mean() >= 0.8
            stats: dict[str, Any] = {
                "table": name,
                "column": col,
                "dtype": str(ser.dtype),
                "missing_pct": missing_pct,
                "nunique": int(ser.nunique(dropna=True)),
                "min": None,
                "p50": None,
                "max": None,
            }
            if is_numeric:
                valid = num_ser.dropna()
                if not valid.empty:
                    stats["min"] = round(float(valid.min()), 4)
                    stats["p50"] = round(float(valid.median()), 4)
                    stats["max"] = round(float(valid.max()), 4)
            column_rows.append(stats)

    overview_df = pd.DataFrame(overview_rows)
    columns_df = pd.DataFrame(column_rows)

    overview_path = out_dir / "data_profile_overview.csv"
    columns_path = out_dir / "data_profile_columns.csv"
    overview_df.to_csv(overview_path, index=False, encoding="utf-8-sig")
    columns_df.to_csv(columns_path, index=False, encoding="utf-8-sig")

    print("\n" + "=" * 78)
    print(f"✅ 健檢報表已匯出：")
    print(f"   - 資料表總覽：{overview_path}")
    print(f"   - 欄位統計表：{columns_path}")
    print("=" * 78)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="台股資料樣態健檢工具（SQLite / CSV）")
    parser.add_argument(
        "--db",
        default="finmind_data/taiwan_market.db",
        help="SQLite 資料庫路徑（預設 finmind_data/taiwan_market.db）",
    )
    parser.add_argument(
        "--csv-dir",
        default="",
        help="若要直接掃描 CSV 資料夾（不讀 SQLite），可指定資料夾路徑",
    )
    parser.add_argument(
        "--out",
        default="finmind_data/profile_report",
        help="健檢報表輸出資料夾",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    if args.csv_dir:
        loaded = load_tables_from_csv_dir(Path(args.csv_dir))
    else:
        db_file = Path(args.db)
        if not db_file.exists():
            print(f"⚠️ 找不到資料庫 {db_file}，改掃描 CSV 資料夾 {db_file.parent} ...")
            loaded = load_tables_from_csv_dir(db_file.parent)
        else:
            loaded = load_tables_from_sqlite(db_file)

    profile_tables(loaded, Path(args.out))