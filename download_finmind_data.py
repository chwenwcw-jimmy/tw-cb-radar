#!/usr/bin/env python3
"""Download 2020-today Taiwan index, futures, and options data from FinMind
and synchronize both CSV files and taiwan_market.db (SQLite).
"""

from __future__ import annotations

import argparse
import calendar
import datetime as dt
import os
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Iterable, Sequence

import pandas as pd
import requests

API_URL = "https://api.finmindtrade.com/api/v4/data"

INDEX_PRICE_COLS = [
    "date",
    "stock_id",
    "Trading_Volume",
    "Trading_money",
    "open",
    "max",
    "min",
    "close",
    "spread",
    "Trading_turnover",
]

INDEX_TR_COLS = ["price", "stock_id", "date"]

FUTURES_DAILY_COLS = [
    "date",
    "futures_id",
    "contract_date",
    "open",
    "max",
    "min",
    "close",
    "spread",
    "spread_per",
    "volume",
    "settlement_price",
    "open_interest",
    "trading_session",
]

FUTURES_INST_COLS = [
    "futures_id",
    "date",
    "institutional_investors",
    "long_deal_volume",
    "long_deal_amount",
    "short_deal_volume",
    "short_deal_amount",
    "long_open_interest_balance_volume",
    "long_open_interest_balance_amount",
    "short_open_interest_balance_volume",
    "short_open_interest_balance_amount",
]

OPTION_DAILY_COLS = [
    "date",
    "option_id",
    "contract_date",
    "strike_price",
    "call_put",
    "open",
    "max",
    "min",
    "close",
    "volume",
    "settlement_price",
    "open_interest",
    "trading_session",
]

OPTION_INST_COLS = [
    "option_id",
    "date",
    "call_put",
    "institutional_investors",
    "long_deal_volume",
    "long_deal_amount",
    "short_deal_volume",
    "short_deal_amount",
    "long_open_interest_balance_volume",
    "long_open_interest_balance_amount",
    "short_open_interest_balance_volume",
    "short_open_interest_balance_amount",
]

INDEX_FUTURES = ["TX", "MTX", "TMF"]
STOCK_FUTURES = ["CDF", "DHF", "QFF"]
ALL_FUTURES = INDEX_FUTURES + STOCK_FUTURES


def iter_month_ranges(start_date: str, end_date: str) -> list[tuple[str, str, str]]:
    start = dt.date.fromisoformat(start_date)
    end = dt.date.fromisoformat(end_date)
    ranges: list[tuple[str, str, str]] = []
    year, month = start.year, start.month
    while (year, month) <= (end.year, end.month):
        first_day = dt.date(year, month, 1)
        last_day = dt.date(year, month, calendar.monthrange(year, month)[1])
        s = max(start, first_day).isoformat()
        e = min(end, last_day).isoformat()
        ranges.append((f"{year:04d}-{month:02d}", s, e))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return ranges


def iter_year_chunks(start_date: str, end_date: str, step_years: int = 2) -> list[tuple[str, str]]:
    start = dt.date.fromisoformat(start_date)
    end = dt.date.fromisoformat(end_date)
    chunks: list[tuple[str, str]] = []
    y = start.year
    while y <= end.year:
        y_end = min(y + step_years - 1, end.year)
        s = max(start, dt.date(y, 1, 1)).isoformat()
        e = min(end, dt.date(y_end, 12, 31)).isoformat()
        chunks.append((s, e))
        y = y_end + 1
    return chunks


class FinMindClient:
    def __init__(self, token: str | None = None, sleep_sec: float = 0.2) -> None:
        self.session = requests.Session()
        self.token = token or os.environ.get("FINMIND_TOKEN") or None
        self.sleep_sec = sleep_sec
        self.request_count = 0

    def fetch(
        self,
        dataset: str,
        data_id: str,
        start_date: str,
        end_date: str,
        max_retries: int = 4,
    ) -> list[dict]:
        params = {
            "dataset": dataset,
            "data_id": data_id,
            "start_date": start_date,
            "end_date": end_date,
        }
        if self.token:
            params["token"] = self.token

        for attempt in range(1, max_retries + 1):
            try:
                self.request_count += 1
                resp = self.session.get(API_URL, params=params, timeout=180)
                if resp.status_code in (402, 429):
                    raise RuntimeError(
                        f"FinMind rate limit / quota exceeded (HTTP {resp.status_code}): {resp.text[:300]}"
                    )
                if resp.status_code >= 500:
                    raise requests.HTTPError(f"HTTP {resp.status_code}: {resp.text[:200]}")
                resp.raise_for_status()
                payload = resp.json()
                status = payload.get("status", resp.status_code)
                if status in (402, 429):
                    raise RuntimeError(f"FinMind rate limit: {payload.get('msg')}")
                if status != 200:
                    raise RuntimeError(f"FinMind API error (status={status}): {payload.get('msg')}")
                if self.sleep_sec > 0:
                    time.sleep(self.sleep_sec)
                return payload.get("data", [])
            except RuntimeError:
                raise
            except Exception as exc:
                if attempt == max_retries:
                    raise RuntimeError(
                        f"Failed {dataset}/{data_id} [{start_date}..{end_date}] after {max_retries} attempts: {exc}"
                    ) from exc
                wait = 2**attempt
                print(
                    f"  [retry {attempt}/{max_retries}] {dataset}/{data_id} {start_date}..{end_date}: {exc}; sleeping {wait}s",
                    flush=True,
                )
                time.sleep(wait)
        return []


def normalize_df(
    rows: list[dict],
    cols: Sequence[str],
    dedup_keys: Sequence[str],
    str_cols: Sequence[str] = (),
) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=list(cols))
    df = pd.DataFrame(rows)
    for col in cols:
        if col not in df.columns:
            df[col] = pd.NA
    df = df[list(cols)].copy()
    for col in str_cols:
        if col in df.columns:
            df[col] = df[col].astype(str).str.strip()
    if dedup_keys:
        df = df.drop_duplicates(subset=list(dedup_keys), keep="last")
    if "date" in df.columns:
        df = df.sort_values(by=list(dedup_keys) if dedup_keys else ["date"]).reset_index(drop=True)
    return df


def save_csv_atomic(df: pd.DataFrame, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    df.to_csv(tmp, index=False)
    os.replace(tmp, path)


def download_all(base_dir: Path, start_date: str, end_date: str, token: str | None) -> None:
    client = FinMindClient(token=token)
    t_start = time.time()

    # 1. Index: TAIEX price & total return
    print(f"[1/4] Downloading TAIEX index ({start_date} .. {end_date})...", flush=True)
    rows = client.fetch("TaiwanStockPrice", "TAIEX", start_date, end_date)
    df_taiex = normalize_df(rows, INDEX_PRICE_COLS, ["date", "stock_id"], str_cols=["date", "stock_id"])
    save_csv_atomic(df_taiex, base_dir / "index" / "TAIEX_price.csv")
    print(f"  TAIEX_price: {len(df_taiex):,} rows ({df_taiex['date'].min()} .. {df_taiex['date'].max()})", flush=True)

    rows = client.fetch("TaiwanStockTotalReturnIndex", "TAIEX", start_date, end_date)
    df_tr = normalize_df(rows, INDEX_TR_COLS, ["date", "stock_id"], str_cols=["date", "stock_id"])
    save_csv_atomic(df_tr, base_dir / "index" / "TAIEX_total_return.csv")
    print(f"  TAIEX_total_return: {len(df_tr):,} rows ({df_tr['date'].min()} .. {df_tr['date'].max()})", flush=True)

    # 2. Futures daily & institutional
    print(f"[2/4] Downloading futures daily & institutional ({start_date} .. {end_date})...", flush=True)
    for code in ALL_FUTURES:
        folder = "futures" if code in INDEX_FUTURES else "stock_futures"
        daily_rows: list[dict] = []
        if code in ("TX", "MTX"):
            for s, e in iter_year_chunks(start_date, end_date, step_years=2):
                chunk = client.fetch("TaiwanFuturesDaily", code, s, e)
                daily_rows.extend(chunk)
        else:
            daily_rows = client.fetch("TaiwanFuturesDaily", code, start_date, end_date)

        df_fd = normalize_df(
            daily_rows,
            FUTURES_DAILY_COLS,
            ["date", "futures_id", "contract_date", "trading_session"],
            str_cols=["date", "futures_id", "contract_date", "trading_session"],
        )
        save_csv_atomic(df_fd, base_dir / folder / f"{code}_daily.csv")
        d_span = f"{df_fd['date'].min()} .. {df_fd['date'].max()}" if len(df_fd) else "empty"
        print(f"  {folder}/{code}_daily.csv: {len(df_fd):,} rows ({d_span})", flush=True)

        inst_rows = client.fetch("TaiwanFuturesInstitutionalInvestors", code, start_date, end_date)
        df_fi = normalize_df(
            inst_rows,
            FUTURES_INST_COLS,
            ["date", "futures_id", "institutional_investors"],
            str_cols=["date", "futures_id", "institutional_investors"],
        )
        save_csv_atomic(df_fi, base_dir / folder / f"{code}_inst.csv")
        i_span = f"{df_fi['date'].min()} .. {df_fi['date'].max()}" if len(df_fi) else "empty"
        print(f"  {folder}/{code}_inst.csv: {len(df_fi):,} rows ({i_span})", flush=True)

    # 3. Options institutional: TXO
    print(f"[3/4] Downloading TXO institutional ({start_date} .. {end_date})...", flush=True)
    opt_inst_rows = client.fetch("TaiwanOptionInstitutionalInvestors", "TXO", start_date, end_date)
    df_oi = normalize_df(
        opt_inst_rows,
        OPTION_INST_COLS,
        ["date", "option_id", "call_put", "institutional_investors"],
        str_cols=["date", "option_id", "call_put", "institutional_investors"],
    )
    save_csv_atomic(df_oi, base_dir / "options" / "TXO_inst.csv")
    print(f"  options/TXO_inst.csv: {len(df_oi):,} rows ({df_oi['date'].min()} .. {df_oi['date'].max()})", flush=True)

    # 4. Options daily: TXO (monthly cached chunks for resumability & low RAM)
    cache_dir = base_dir / ".cache_txo_monthly"
    cache_dir.mkdir(parents=True, exist_ok=True)
    months = iter_month_ranges(start_date, end_date)
    print(f"[4/4] Downloading TXO daily monthly chunks ({len(months)} months)...", flush=True)
    total_txo_rows = 0
    for idx, (ym, s, e) in enumerate(months, start=1):
        chunk_path = cache_dir / f"TXO_daily_{ym}.csv"
        is_latest_month = idx == len(months)
        if chunk_path.exists() and not is_latest_month:
            # Quick line count for cached month
            with chunk_path.open("rb") as fh:
                n_lines = max(0, sum(1 for _ in fh) - 1)
            total_txo_rows += n_lines
            if idx % 12 == 0 or idx == 1:
                print(f"  [{idx:02d}/{len(months)}] {ym}: cached ({n_lines:,} rows)", flush=True)
            continue

        t0 = time.time()
        rows = client.fetch("TaiwanOptionDaily", "TXO", s, e)
        df_m = normalize_df(
            rows,
            OPTION_DAILY_COLS,
            ["date", "option_id", "contract_date", "strike_price", "call_put", "trading_session"],
            str_cols=["date", "option_id", "contract_date", "call_put", "trading_session"],
        )
        save_csv_atomic(df_m, chunk_path)
        total_txo_rows += len(df_m)
        if idx % 6 == 0 or idx == 1 or idx == len(months):
            print(
                f"  [{idx:02d}/{len(months)}] {ym}: {len(df_m):,} rows in {time.time() - t0:.1f}s (cum={total_txo_rows:,}, reqs={client.request_count})",
                flush=True,
            )

    print(
        f"Download complete! Total API requests={client.request_count}, TXO rows={total_txo_rows:,}, elapsed={time.time() - t_start:.1f}s",
        flush=True,
    )


def merge_txo_csv(base_dir: Path, start_date: str, end_date: str) -> tuple[int, list[Path]]:
    cache_dir = base_dir / ".cache_txo_monthly"
    months = iter_month_ranges(start_date, end_date)
    chunk_paths = [cache_dir / f"TXO_daily_{ym}.csv" for ym, _, _ in months]
    missing = [p.name for p in chunk_paths if not p.exists()]
    if missing:
        raise FileNotFoundError(f"Missing TXO monthly chunks: {missing[:10]} (total {len(missing)})")

    out_path = base_dir / "options" / "TXO_daily.csv"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_suffix(".csv.tmp")

    total_rows = 0
    header_written = False
    with tmp_path.open("w", encoding="utf-8", newline="") as out_f:
        for p in chunk_paths:
            with p.open("r", encoding="utf-8", newline="") as in_f:
                header = in_f.readline()
                if not header:
                    continue
                if not header_written:
                    out_f.write(header)
                    header_written = True
                for line in in_f:
                    out_f.write(line)
                    total_rows += 1
    os.replace(tmp_path, out_path)
    print(f"Merged options/TXO_daily.csv: {total_rows:,} rows ({out_path.stat().st_size / 1e6:.1f} MB)", flush=True)
    return total_rows, chunk_paths


def sync_sqlite(base_dir: Path, db_path: Path, start_date: str, end_date: str, txo_chunks: Iterable[Path]) -> None:
    t0 = time.time()
    print(f"Syncing SQLite database: {db_path} ...", flush=True)
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA temp_store = MEMORY")
        conn.execute("PRAGMA cache_size = -131072")  # 128 MB

        # 1. index_daily_price
        df_taiex = pd.read_csv(base_dir / "index" / "TAIEX_price.csv", dtype={"date": str, "stock_id": str})
        conn.execute(
            "DELETE FROM index_daily_price WHERE stock_id = 'TAIEX' AND date BETWEEN ? AND ?",
            (start_date, end_date),
        )
        df_taiex.to_sql("index_daily_price", conn, if_exists="append", index=False)
        conn.execute('CREATE INDEX IF NOT EXISTS "idx_index_daily_price_keys" ON "index_daily_price" ("date", "stock_id")')
        conn.commit()
        print(f"  index_daily_price synced: {len(df_taiex):,} rows", flush=True)

        # 2. index_total_return
        df_tr = pd.read_csv(base_dir / "index" / "TAIEX_total_return.csv", dtype={"date": str, "stock_id": str})
        conn.execute(
            "DELETE FROM index_total_return WHERE stock_id = 'TAIEX' AND date BETWEEN ? AND ?",
            (start_date, end_date),
        )
        df_tr.to_sql("index_total_return", conn, if_exists="append", index=False)
        conn.execute('CREATE INDEX IF NOT EXISTS "idx_index_total_return_keys" ON "index_total_return" ("date", "stock_id")')
        conn.commit()
        print(f"  index_total_return synced: {len(df_tr):,} rows", flush=True)

        # 3. futures_daily
        placeholders = ",".join("?" for _ in ALL_FUTURES)
        conn.execute(
            f"DELETE FROM futures_daily WHERE futures_id IN ({placeholders}) AND date BETWEEN ? AND ?",
            (*ALL_FUTURES, start_date, end_date),
        )
        total_fd = 0
        for code in ALL_FUTURES:
            folder = "futures" if code in INDEX_FUTURES else "stock_futures"
            df_fd = pd.read_csv(
                base_dir / folder / f"{code}_daily.csv",
                dtype={"date": str, "futures_id": str, "contract_date": str, "trading_session": str},
            )
            if len(df_fd):
                df_fd.to_sql("futures_daily", conn, if_exists="append", index=False, chunksize=50000)
                total_fd += len(df_fd)
        conn.execute(
            'CREATE INDEX IF NOT EXISTS "idx_futures_daily_keys" ON "futures_daily" ("date", "futures_id", "contract_date", "trading_session")'
        )
        conn.commit()
        print(f"  futures_daily synced: {total_fd:,} rows", flush=True)

        # 4. futures_institutional (new table)
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS "futures_institutional" (
                "futures_id" TEXT,
                "date" TEXT,
                "institutional_investors" TEXT,
                "long_deal_volume" INTEGER,
                "long_deal_amount" INTEGER,
                "short_deal_volume" INTEGER,
                "short_deal_amount" INTEGER,
                "long_open_interest_balance_volume" INTEGER,
                "long_open_interest_balance_amount" INTEGER,
                "short_open_interest_balance_volume" INTEGER,
                "short_open_interest_balance_amount" INTEGER
            )
            """
        )
        conn.execute(
            f"DELETE FROM futures_institutional WHERE futures_id IN ({placeholders}) AND date BETWEEN ? AND ?",
            (*ALL_FUTURES, start_date, end_date),
        )
        total_fi = 0
        for code in ALL_FUTURES:
            folder = "futures" if code in INDEX_FUTURES else "stock_futures"
            df_fi = pd.read_csv(
                base_dir / folder / f"{code}_inst.csv",
                dtype={"date": str, "futures_id": str, "institutional_investors": str},
            )
            if len(df_fi):
                df_fi.to_sql("futures_institutional", conn, if_exists="append", index=False, chunksize=50000)
                total_fi += len(df_fi)
        conn.execute(
            'CREATE INDEX IF NOT EXISTS "idx_futures_institutional_keys" ON "futures_institutional" ("date", "futures_id", "institutional_investors")'
        )
        conn.commit()
        print(f"  futures_institutional synced: {total_fi:,} rows", flush=True)

        # 5. option_institutional (fix index to include call_put & institutional_investors)
        df_oi = pd.read_csv(
            base_dir / "options" / "TXO_inst.csv",
            dtype={"date": str, "option_id": str, "call_put": str, "institutional_investors": str},
        )
        conn.execute(
            "DELETE FROM option_institutional WHERE option_id = 'TXO' AND date BETWEEN ? AND ?",
            (start_date, end_date),
        )
        df_oi.to_sql("option_institutional", conn, if_exists="append", index=False, chunksize=50000)
        conn.execute('DROP INDEX IF EXISTS "idx_option_institutional_keys"')
        conn.execute(
            'CREATE INDEX "idx_option_institutional_keys" ON "option_institutional" ("date", "option_id", "call_put", "institutional_investors")'
        )
        conn.commit()
        print(f"  option_institutional synced: {len(df_oi):,} rows", flush=True)

        # 6. option_daily (drop index during bulk load for speed, recreate after)
        print("  Loading option_daily (bulk mode)...", flush=True)
        conn.execute('DROP INDEX IF EXISTS "idx_option_daily_keys"')
        conn.execute(
            "DELETE FROM option_daily WHERE option_id = 'TXO' AND date BETWEEN ? AND ?",
            (start_date, end_date),
        )
        conn.commit()

        insert_sql = (
            'INSERT INTO "option_daily" '
            '("date","option_id","contract_date","strike_price","call_put","open","max","min","close","volume","settlement_price","open_interest","trading_session") '
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
        )
        total_od = 0
        chunk_list = list(txo_chunks)
        for idx, p in enumerate(chunk_list, start=1):
            df_m = pd.read_csv(
                p,
                dtype={"date": str, "option_id": str, "contract_date": str, "call_put": str, "trading_session": str},
            )
            if len(df_m):
                # Convert NaN to None for clean SQLite NULLs
                df_m = df_m[OPTION_DAILY_COLS].where(pd.notnull(df_m), None)
                conn.executemany(insert_sql, df_m.itertuples(index=False, name=None))
                conn.commit()
                total_od += len(df_m)
            if idx % 12 == 0 or idx == len(chunk_list):
                print(f"    option_daily chunk {idx}/{len(chunk_list)}: cum={total_od:,} rows", flush=True)

        print("  Building idx_option_daily_keys index...", flush=True)
        t_idx = time.time()
        conn.execute(
            'CREATE INDEX "idx_option_daily_keys" ON "option_daily" ("date", "option_id", "contract_date", "strike_price", "call_put", "trading_session")'
        )
        conn.commit()
        print(f"  Index built in {time.time() - t_idx:.1f}s", flush=True)

        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("PRAGMA journal_mode = DELETE")
        conn.commit()
    finally:
        conn.close()

    print(
        f"SQLite sync complete in {time.time() - t0:.1f}s ({db_path.stat().st_size / 1e6:.1f} MB)",
        flush=True,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Download FinMind Taiwan market data (2020-today)")
    parser.add_argument("--start-date", default="2020-01-01")
    parser.add_argument("--end-date", default=dt.date.today().isoformat())
    parser.add_argument("--token", default=None, help="FinMind API token (or set FINMIND_TOKEN)")
    parser.add_argument("--db", default="taiwan_market.db")
    parser.add_argument("--download-only", action="store_true")
    parser.add_argument("--sync-only", action="store_true")
    parser.add_argument("--keep-cache", action="store_true")
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent
    db_path = base_dir / args.db

    if not args.sync_only:
        download_all(base_dir, args.start_date, args.end_date, args.token)

    if not args.download_only:
        _, txo_chunks = merge_txo_csv(base_dir, args.start_date, args.end_date)
        sync_sqlite(base_dir, db_path, args.start_date, args.end_date, txo_chunks)
        if not args.keep_cache:
            cache_dir = base_dir / ".cache_txo_monthly"
            if cache_dir.exists():
                shutil.rmtree(cache_dir)
                print("Cleaned up .cache_txo_monthly/", flush=True)

    return 0


if __name__ == "__main__":
    sys.exit(main())
