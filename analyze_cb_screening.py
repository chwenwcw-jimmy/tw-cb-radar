#!/usr/bin/env python3
"""Compute Taiwan CB theoretical prices (Tsiveriotis-Fernandes CRR binomial tree)
and financial health scores (2026 Q3 TWSE/TPEx financials + Oct 2026 revenues),
then export two screening lists:
  1. Market price < Theoretical price (undervalued CBs)
  2. Market price < 100 & Financially healthy CBs
"""

from __future__ import annotations

import csv
import datetime as dt
import json
import math
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

AS_OF_DATE_STR = "2026-12-04"
AS_OF_DATE = dt.date(2026, 12, 4)
RECENT_DATES = ["20261130", "20261201", "20261202", "20261203", "20261204"]

RF_RATE = 0.015       # 1.50% Taiwan risk-free benchmark
CS_BASE = 0.020       # 2.00% base credit spread (total risky rate = 3.50%)
CS_STRICT = 0.030     # 3.00% conservative credit spread (total risky rate = 4.50%)
VOL_FLOOR = 0.15
VOL_CAP = 0.70


def to_float(val) -> float:
    if val is None:
        return np.nan
    s = str(val).strip().replace(",", "").replace("%", "")
    if not s or s in ("-", "--", "N/A", "nan", "None"):
        return np.nan
    try:
        return float(s)
    except ValueError:
        return np.nan


def parse_ymd(val: str) -> dt.date | None:
    s = str(val or "").strip()
    if not s:
        return None
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def crr_cb_price(
    spot: float,
    conv_price: float,
    t_mat: float,
    vol: float,
    rf: float = RF_RATE,
    cs: float = CS_BASE,
    coupon_rate: float = 0.0,
    t_conv_start: float = 0.0,
    t_put: float | None = None,
    put_price: float = 0.0,
    n_steps: int = 100,
) -> tuple[float, float]:
    """Tsiveriotis-Fernandes CRR binomial tree pricing for a convertible bond.

    Returns: (theoretical_price, pure_bond_floor)
    """
    if not (spot > 0 and conv_price > 0 and t_mat > 0 and vol > 0):
        return np.nan, np.nan

    cr = 100.0 / conv_price
    rd = rf + cs

    # Pure bond floor (PV of redemption + coupons, accounting for put option if any)
    pv_coupons = 0.0
    if coupon_rate > 0:
        # Approximate annual coupon payments
        k = 1
        while k <= math.ceil(t_mat):
            t_c = min(float(k), t_mat)
            pv_coupons += (100.0 * coupon_rate) * math.exp(-rd * t_c)
            k += 1
    bf_mat = 100.0 * math.exp(-rd * t_mat) + pv_coupons
    bf_put = 0.0
    if t_put is not None and 0 < t_put < t_mat and put_price >= 100.0:
        bf_put = put_price * math.exp(-rd * t_put)
    bond_floor = max(bf_mat, bf_put)

    dt_step = t_mat / n_steps
    u = math.exp(vol * math.sqrt(dt_step))
    d = 1.0 / u
    disc_rf = math.exp(-rf * dt_step)
    disc_rd = math.exp(-rd * dt_step)
    p = (math.exp(rf * dt_step) - d) / (u - d)
    p = min(max(p, 0.0), 1.0)
    q = 1.0 - p

    put_step = None
    if t_put is not None and 0 < t_put < t_mat and put_price >= 100.0:
        put_step = int(round(t_put / dt_step))
        put_step = min(max(put_step, 1), n_steps - 1)

    conv_start_step = int(math.ceil(max(0.0, t_conv_start) / dt_step))

    # Terminal nodes
    j = np.arange(n_steps + 1)
    s_term = spot * (u ** (n_steps - j)) * (d ** j)
    parity_term = cr * s_term
    redemption = 100.0 + (100.0 * coupon_rate * min(1.0, t_mat) if coupon_rate > 0 else 0.0)

    convert_mask = parity_term >= redemption
    eq = np.where(convert_mask, parity_term, 0.0)
    debt = np.where(convert_mask, 0.0, redemption)

    # Periodic coupon accrual per step (continuous approximation if coupon > 0)
    step_coupon = 100.0 * coupon_rate * dt_step if coupon_rate > 0 else 0.0

    for i in range(n_steps - 1, -1, -1):
        eq_cont = disc_rf * (p * eq[:-1] + q * eq[1:])
        debt_cont = disc_rd * (p * debt[:-1] + q * debt[1:]) + step_coupon
        v_cont = eq_cont + debt_cont

        # Puttable check
        if put_step is not None and i == put_step:
            put_mask = put_price > v_cont
            eq_cont = np.where(put_mask, 0.0, eq_cont)
            debt_cont = np.where(put_mask, put_price, debt_cont)
            v_cont = eq_cont + debt_cont

        # Conversion check
        if i >= conv_start_step:
            jj = np.arange(i + 1)
            s_i = spot * (u ** (i - jj)) * (d ** jj)
            par_i = cr * s_i
            conv_mask = par_i > v_cont
            eq = np.where(conv_mask, par_i, eq_cont)
            debt = np.where(conv_mask, 0.0, debt_cont)
        else:
            eq, debt = eq_cont, debt_cont

    theo = float(eq[0] + debt[0])
    return theo, float(bond_floor)


def load_tpex_rsdrs001(path: Path) -> pd.DataFrame:
    lines = path.read_bytes().decode("cp950", errors="ignore").splitlines()
    header = next(csv.reader([l for l in lines if l.startswith("HEADER,")][:1]))[1:]
    body = [r[1:] for r in csv.reader([l for l in lines if l.startswith("BODY,")])]
    df = pd.DataFrame(body, columns=header)
    for c in df.columns:
        df[c] = df[c].astype(str).str.strip()
    return df


def load_recent_quotes(raw_dir: Path) -> pd.DataFrame:
    records = []
    for d in RECENT_DATES:
        p = raw_dir / f"RSta0113.{d}-C.csv"
        if not p.exists():
            continue
        lines = p.read_bytes().decode("cp950", errors="ignore").splitlines()
        header = next(csv.reader([l for l in lines if l.startswith("HEADER,")][:1]))[1:]
        body = [r[1:] for r in csv.reader([l for l in lines if l.startswith("BODY,")])]
        df = pd.DataFrame(body, columns=header)
        for c in df.columns:
            df[c] = df[c].astype(str).str.strip()
        df = df[(df["交易"] == "等價") & (df["代號"] != "")].copy()
        df["trade_date"] = f"{d[:4]}-{d[4:6]}-{d[6:8]}"
        df["close_p"] = df["收市"].apply(to_float)
        df["avg_p"] = df["均價"].apply(to_float)
        df["vol_lots"] = df["單位"].apply(to_float).fillna(0.0)
        records.append(df[["代號", "trade_date", "close_p", "avg_p", "vol_lots"]])

    all_q = pd.concat(records, ignore_index=True)
    agg_rows = []
    for cb_id, grp in all_q.groupby("代號"):
        grp = grp.sort_values("trade_date")
        vol_5d = float(grp["vol_lots"].sum())
        today_row = grp[grp["trade_date"] == AS_OF_DATE_STR]
        vol_today = float(today_row["vol_lots"].iloc[0]) if len(today_row) else 0.0
        close_today = float(today_row["close_p"].iloc[0]) if len(today_row) else np.nan

        traded = grp[grp["close_p"].notna() & (grp["close_p"] > 0)]
        last_close = float(traded["close_p"].iloc[-1]) if len(traded) else np.nan
        last_trade_date = str(traded["trade_date"].iloc[-1]) if len(traded) else ""
        agg_rows.append(
            {
                "cb_id": cb_id,
                "close_today": close_today,
                "vol_today": int(round(vol_today)),
                "vol_5d": int(round(vol_5d)),
                "last_close_5d": last_close,
                "last_trade_date_5d": last_trade_date,
            }
        )
    return pd.DataFrame(agg_rows)


def load_financials(raw_dir: Path) -> pd.DataFrame:
    bs_map: dict[str, dict] = {}
    is_map: dict[str, dict] = {}
    rev_map: dict[str, dict] = {}

    for market_prefix in ("twse", "tpex"):
        for ind in ("ci", "fh", "bd", "basi", "ins", "mim"):
            p_bs = raw_dir / f"{market_prefix}_bs_{ind}.json"
            if p_bs.exists():
                for row in json.loads(p_bs.read_text(encoding="utf-8")):
                    code = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
                    if not code:
                        continue
                    bs_map[code] = {
                        "market": "TWSE" if market_prefix == "twse" else "TPEx",
                        "fin_industry_form": ind,
                        "fin_period": f"{row.get('年度','')}-Q{row.get('季別','')}",
                        "company_name": str(row.get("公司名稱") or row.get("CompanyName") or "").strip(),
                        "current_assets_k": to_float(row.get("流動資產")),
                        "total_assets_k": to_float(row.get("資產總計")),
                        "current_liab_k": to_float(row.get("流動負債")),
                        "total_liab_k": to_float(row.get("負債總計")),
                        "retained_earnings_k": to_float(row.get("保留盈餘")),
                        "equity_k": to_float(row.get("權益總計")),
                        "parent_equity_k": to_float(row.get("歸屬於母公司業主之權益合計")),
                        "nav_per_share": to_float(row.get("每股參考淨值")),
                    }

            p_is = raw_dir / f"{market_prefix}_is_{ind}.json"
            if p_is.exists():
                for row in json.loads(p_is.read_text(encoding="utf-8")):
                    code = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
                    if not code:
                        continue
                    is_map[code] = {
                        "rev_q1q3_k": to_float(row.get("營業收入")),
                        "gross_profit_q1q3_k": to_float(row.get("營業毛利（毛損）淨額") or row.get("營業毛利（毛損）")),
                        "op_income_q1q3_k": to_float(row.get("營業利益（損失）")),
                        "net_income_q1q3_k": to_float(row.get("本期淨利（淨損）")),
                        "parent_net_income_q1q3_k": to_float(row.get("淨利（淨損）歸屬於母公司業主")),
                        "eps_q1q3": to_float(row.get("基本每股盈餘（元）")),
                    }

        p_rev = raw_dir / f"{market_prefix}_rev.json"
        if p_rev.exists():
            for row in json.loads(p_rev.read_text(encoding="utf-8")):
                code = str(row.get("公司代號") or "").strip()
                if not code:
                    continue
                rev_map[code] = {
                    "industry": str(row.get("產業別") or "").strip(),
                    "rev_month_ym": str(row.get("資料年月") or "").strip(),
                    "rev_oct_yoy_pct": to_float(row.get("營業收入-去年同月增減(%)")),
                    "rev_ytd_yoy_pct": to_float(row.get("累計營業收入-前期比較增減(%)")),
                }

    all_codes = sorted(set(bs_map) | set(is_map) | set(rev_map))
    rows = []
    for code in all_codes:
        rec = {"stock_id": code}
        rec.update(bs_map.get(code, {}))
        rec.update(is_map.get(code, {}))
        rec.update(rev_map.get(code, {}))
        rows.append(rec)
    return pd.DataFrame(rows)


def compute_fin_health_score(row: pd.Series) -> float:
    """0-100 composite financial health score for CB credit/fundamental screening."""
    score = 0.0
    # 1. Debt ratio (max 25 pts): lower is safer
    dr = row["debt_ratio_pct"]
    if pd.notna(dr):
        if dr <= 30:
            score += 25
        elif dr <= 40:
            score += 21
        elif dr <= 50:
            score += 16
        elif dr <= 55:
            score += 11
        elif dr <= 65:
            score += 5

    # 2. Current ratio (max 20 pts): higher liquidity is safer
    cr = row["current_ratio_pct"]
    if pd.notna(cr):
        if cr >= 250:
            score += 20
        elif cr >= 200:
            score += 17
        elif cr >= 150:
            score += 13
        elif cr >= 120:
            score += 7

    # 3. Equity / CB Remaining Balance coverage (max 20 pts)
    cov = row["equity_to_cb_bal"]
    if pd.notna(cov):
        if cov >= 15:
            score += 20
        elif cov >= 8:
            score += 16
        elif cov >= 5:
            score += 12
        elif cov >= 3:
            score += 8
        elif cov >= 1.5:
            score += 3

    # 4. Operating Margin (max 15 pts)
    om = row["op_margin_pct"]
    if pd.notna(om):
        if om >= 15:
            score += 15
        elif om >= 10:
            score += 12
        elif om >= 5:
            score += 9
        elif om >= 3:
            score += 6
        elif om > 0:
            score += 3

    # 5. Annualized ROE (max 10 pts)
    roe = row["roe_ann_pct"]
    if pd.notna(roe):
        if roe >= 15:
            score += 10
        elif roe >= 10:
            score += 8
        elif roe >= 6:
            score += 6
        elif roe > 0:
            score += 3

    # 6. YTD Revenue YoY growth (max 10 pts)
    yoy = row["rev_ytd_yoy_pct"]
    if pd.notna(yoy):
        if yoy >= 15:
            score += 10
        elif yoy >= 5:
            score += 8
        elif yoy >= 0:
            score += 5
        elif yoy >= -10:
            score += 2

    return round(score, 1)


def main() -> None:
    base = Path(__file__).resolve().parent
    raw_dir = base / "cb" / "raw_20261204"
    out_dir = base / "cb"

    df_info = load_tpex_rsdrs001(raw_dir / "RSdrs001.20261204-C.csv")
    df_q = load_recent_quotes(raw_dir)
    df_vol = pd.read_csv(raw_dir / "underlying_volatility.csv", dtype={"stock_id": str})
    df_fin = load_financials(raw_dir)
    cf_path = raw_dir / "cb_cashflow_2026q3.csv"
    df_cf = pd.read_csv(cf_path, dtype={"stock_id": str}) if cf_path.exists() else pd.DataFrame(columns=["stock_id"])

    df = df_info.rename(
        columns={
            "債券代碼": "cb_id",
            "債券簡稱": "cb_name",
            "轉換起日": "conv_start_date",
            "轉換迄日": "maturity_date",
            "轉換價格": "conv_price_raw",
            "下次轉換價格生效日期": "next_conv_reset_date",
            "最近賣回權起日": "put_start_date",
            "最近賣回權迄日": "put_end_date",
            "最近賣回權價格": "put_price_raw",
            "強制贖回起日": "call_notice_start",
            "強制贖回迄日": "call_notice_end",
            "強制贖回價格": "call_price_raw",
            "終止櫃檯買賣日": "delist_date",
            "原始發行總額": "orig_issue_ntd",
            "上月底發行餘額": "rem_bal_ntd",
            "轉債參考價格": "ref_price_raw",
            "轉換標的股票價格": "tpex_stock_price_raw",
            "停止交易起日": "halt_start",
            "停止交易迄日": "halt_end",
            "票面利率": "coupon_rate_raw",
        }
    ).copy()

    df["stock_id"] = df["cb_id"].str[:4]
    df["is_exchangeable"] = (df["cb_id"].str.len() == 6).astype(int)
    df["conv_price"] = df["conv_price_raw"].apply(to_float)
    df["put_price"] = df["put_price_raw"].apply(to_float).fillna(0.0)
    df["call_price"] = df["call_price_raw"].apply(to_float).fillna(0.0)
    df["orig_issue_ntd"] = df["orig_issue_ntd"].apply(to_float)
    df["rem_bal_ntd"] = df["rem_bal_ntd"].apply(to_float)
    df["ref_price"] = df["ref_price_raw"].apply(to_float)
    df["tpex_stock_price"] = df["tpex_stock_price_raw"].apply(to_float)
    df["coupon_rate"] = df["coupon_rate_raw"].apply(to_float).fillna(0.0) / 100.0

    # Merge quotes, volatility, financials
    df = df.merge(df_q, on="cb_id", how="left")
    df = df.merge(
        df_vol[["stock_id", "market", "last_close", "high_52w", "low_52w", "hv_60d", "hv_120d", "hv_250d"]],
        on="stock_id",
        how="left",
        suffixes=("", "_vol"),
    )
    df = df.merge(df_fin, on="stock_id", how="left", suffixes=("", "_fin"))
    if not df_cf.empty:
        df = df.merge(df_cf, on="stock_id", how="left")
    else:
        for c in ("cf_date", "ocf_ytd_ntd", "ocf_q3_ntd", "capex_ytd_ntd", "fcf_ytd_ntd", "cash_end_ntd"):
            df[c] = np.nan

    # Market price selection
    def pick_mkt_price(r):
        if pd.notna(r["close_today"]) and r["close_today"] > 0:
            return r["close_today"], "close_1204"
        if pd.notna(r["last_close_5d"]) and r["last_close_5d"] > 0:
            return r["last_close_5d"], "close_5d"
        return r["ref_price"], "ref_only"

    picked = df.apply(pick_mkt_price, axis=1)
    df["mkt_price"] = [x[0] for x in picked]
    df["price_source"] = [x[1] for x in picked]

    # Underlying stock price (use TPEx stock price; fallback to Yahoo last_close if 0)
    df["stock_price"] = np.where(
        (df["tpex_stock_price"].notna()) & (df["tpex_stock_price"] > 0),
        df["tpex_stock_price"],
        df["last_close"],
    )

    # Derived CB terms
    df["rem_bal_pct"] = (df["rem_bal_ntd"] / df["orig_issue_ntd"] * 100.0).round(2)
    df["rem_bal_m"] = (df["rem_bal_ntd"] / 1e6).round(1)  # 百萬台幣
    df["parity"] = np.where(df["conv_price"] > 0, (100.0 / df["conv_price"]) * df["stock_price"], np.nan)
    df["conv_premium_pct"] = np.where(df["parity"] > 0, (df["mkt_price"] / df["parity"] - 1.0) * 100.0, np.nan)

    # Compute T_mat, T_put, YTM, YTP, Theoretical prices
    t_mat_list, t_put_list = [], []
    ytm_list, ytp_list = [], []
    vol_used_list = []
    theo_base_list, bf_base_list, theo_strict_list = [], [], []

    for _, r in df.iterrows():
        d_mat = parse_ymd(r["maturity_date"])
        d_cs = parse_ymd(r["conv_start_date"])
        d_put = parse_ymd(r["put_end_date"])
        t_mat = (d_mat - AS_OF_DATE).days / 365.0 if d_mat else np.nan
        t_cs = max(0.0, (d_cs - AS_OF_DATE).days / 365.0) if d_cs else 0.0
        t_put = (d_put - AS_OF_DATE).days / 365.0 if (d_put and r["put_price"] >= 100.0 and d_put > AS_OF_DATE) else None

        t_mat_list.append(round(t_mat, 3) if pd.notna(t_mat) else np.nan)
        t_put_list.append(round(t_put, 3) if t_put is not None else np.nan)

        mp = r["mkt_price"]
        cpn = float(r["coupon_rate"] or 0.0)
        if pd.notna(mp) and mp > 0 and pd.notna(t_mat) and t_mat > 0.05:
            # Approximate YTM (exact for 0-coupon, linear coupon adjustment if coupon > 0)
            ytm = (((100.0 + 100.0 * cpn * t_mat) / mp) ** (1.0 / t_mat) - 1.0) * 100.0
        else:
            ytm = np.nan
        ytm_list.append(round(ytm, 2) if pd.notna(ytm) else np.nan)

        if pd.notna(mp) and mp > 0 and t_put is not None and t_put > 0.05:
            ytp = ((r["put_price"] / mp) ** (1.0 / t_put) - 1.0) * 100.0
        else:
            ytp = np.nan
        ytp_list.append(round(ytp, 2) if pd.notna(ytp) else np.nan)

        raw_vol = r["hv_250d"] if pd.notna(r["hv_250d"]) else r["hv_120d"]
        if pd.notna(raw_vol):
            vol_used = min(max(float(raw_vol), VOL_FLOOR), VOL_CAP)
        else:
            vol_used = np.nan
        vol_used_list.append(round(vol_used * 100.0, 2) if pd.notna(vol_used) else np.nan)

        if r["is_exchangeable"] == 1 or pd.isna(t_mat) or t_mat <= 0.02 or pd.isna(vol_used):
            theo_base_list.append(np.nan)
            bf_base_list.append(np.nan)
            theo_strict_list.append(np.nan)
        else:
            tb, bf = crr_cb_price(
                spot=float(r["stock_price"]),
                conv_price=float(r["conv_price"]),
                t_mat=float(t_mat),
                vol=vol_used,
                rf=RF_RATE,
                cs=CS_BASE,
                coupon_rate=cpn,
                t_conv_start=t_cs,
                t_put=t_put,
                put_price=float(r["put_price"]),
            )
            ts, _ = crr_cb_price(
                spot=float(r["stock_price"]),
                conv_price=float(r["conv_price"]),
                t_mat=float(t_mat),
                vol=vol_used,
                rf=RF_RATE,
                cs=CS_STRICT,
                coupon_rate=cpn,
                t_conv_start=t_cs,
                t_put=t_put,
                put_price=float(r["put_price"]),
            )
            theo_base_list.append(round(tb, 2) if pd.notna(tb) else np.nan)
            bf_base_list.append(round(bf, 2) if pd.notna(bf) else np.nan)
            theo_strict_list.append(round(ts, 2) if pd.notna(ts) else np.nan)

    df["years_to_mat"] = t_mat_list
    df["years_to_put"] = t_put_list
    df["ytm_pct"] = ytm_list
    df["ytp_pct"] = ytp_list
    df["vol_used_pct"] = vol_used_list
    df["hv_250d_pct"] = (df["hv_250d"] * 100.0).round(2)
    df["theo_price"] = theo_base_list
    df["theo_price_strict"] = theo_strict_list
    df["bond_floor"] = bf_base_list
    df["discount_pts"] = (df["theo_price"] - df["mkt_price"]).round(2)
    df["discount_pct"] = ((df["theo_price"] - df["mkt_price"]) / df["theo_price"] * 100.0).round(2)
    df["discount_strict_pct"] = ((df["theo_price_strict"] - df["mkt_price"]) / df["theo_price_strict"] * 100.0).round(2)

    # Financial health ratios (all BS/IS amounts are in NT$1,000; rem_bal_ntd is in NT$1)
    df["debt_ratio_pct"] = np.where(df["total_assets_k"] > 0, df["total_liab_k"] / df["total_assets_k"] * 100.0, np.nan).round(2)
    df["current_ratio_pct"] = np.where(df["current_liab_k"] > 0, df["current_assets_k"] / df["current_liab_k"] * 100.0, np.nan).round(1)
    df["op_margin_pct"] = np.where(df["rev_q1q3_k"] > 0, df["op_income_q1q3_k"] / df["rev_q1q3_k"] * 100.0, np.nan).round(2)
    df["net_margin_pct"] = np.where(df["rev_q1q3_k"] > 0, df["net_income_q1q3_k"] / df["rev_q1q3_k"] * 100.0, np.nan).round(2)
    # Annualize Q1-Q3 (3 quarters -> * 4/3) ROE on equity
    eq_base = np.where(df["parent_equity_k"] > 0, df["parent_equity_k"], df["equity_k"])
    ni_base = np.where(df["parent_net_income_q1q3_k"].notna(), df["parent_net_income_q1q3_k"], df["net_income_q1q3_k"])
    df["roe_ann_pct"] = np.where(eq_base > 0, (ni_base / eq_base) * (4.0 / 3.0) * 100.0, np.nan).round(2)
    df["equity_to_cb_bal"] = np.where(
        (df["rem_bal_ntd"] > 0) & (df["equity_k"] > 0),
        (df["equity_k"] * 1000.0) / df["rem_bal_ntd"],
        np.nan,
    ).round(2)
    df["ocf_ytd_m"] = (df["ocf_ytd_ntd"] / 1e6).round(1)
    df["ocf_q3_m"] = (df["ocf_q3_ntd"] / 1e6).round(1)
    df["fcf_ytd_m"] = (df["fcf_ytd_ntd"] / 1e6).round(1)
    df["cash_end_m"] = (df["cash_end_ntd"] / 1e6).round(1)
    df["cash_to_cb_bal"] = np.where(
        (df["rem_bal_ntd"] > 0) & (df["cash_end_ntd"] > 0),
        df["cash_end_ntd"] / df["rem_bal_ntd"],
        np.nan,
    ).round(2)
    df["ocf_to_ni_ratio"] = np.where(
        (df["net_income_q1q3_k"] > 0) & (df["ocf_ytd_ntd"].notna()),
        df["ocf_ytd_ntd"] / (df["net_income_q1q3_k"] * 1000.0),
        np.nan,
    ).round(2)
    df["fin_score"] = df.apply(compute_fin_health_score, axis=1)

    # Clean active status flags
    df["in_lockup"] = df["conv_start_date"].apply(
        lambda s: 1 if (parse_ymd(s) is not None and parse_ymd(s) > AS_OF_DATE) else 0
    )
    df["is_delisting"] = (df["delist_date"] != "").astype(int)
    df["is_called"] = (df["call_notice_start"] != "").astype(int)
    df["is_clean_active"] = (
        (df["is_exchangeable"] == 0)
        & (df["is_delisting"] == 0)
        & (df["is_called"] == 0)
        & (df["years_to_mat"] >= 0.25)
        & (df["rem_bal_m"] >= 50.0)
        & (df["mkt_price"] > 0)
        & (df["theo_price"].notna())
    ).astype(int)

    # Select output columns
    out_cols = [
        "cb_id", "cb_name", "stock_id", "market", "industry",
        "mkt_price", "price_source", "vol_today", "vol_5d",
        "stock_price", "conv_price", "parity", "conv_premium_pct",
        "theo_price", "theo_price_strict", "bond_floor",
        "discount_pts", "discount_pct", "discount_strict_pct",
        "vol_used_pct", "hv_250d_pct",
        "conv_start_date", "in_lockup",
        "maturity_date", "years_to_mat", "put_end_date", "put_price", "years_to_put",
        "ytm_pct", "ytp_pct", "rem_bal_m", "rem_bal_pct",
        "fin_period", "eps_q1q3", "op_margin_pct", "net_margin_pct", "roe_ann_pct",
        "debt_ratio_pct", "current_ratio_pct", "equity_to_cb_bal",
        "ocf_ytd_m", "ocf_q3_m", "fcf_ytd_m", "cash_end_m", "cash_to_cb_bal", "ocf_to_ni_ratio",
        "retained_earnings_k", "rev_oct_yoy_pct", "rev_ytd_yoy_pct", "fin_score",
        "is_clean_active", "is_delisting", "is_called", "is_exchangeable",
    ]
    df_out = df[out_cols].copy()
    df_out["parity"] = df_out["parity"].round(2)
    df_out["conv_premium_pct"] = df_out["conv_premium_pct"].round(2)

    # Screen 1: Market price < Theoretical price (active, meaningful discount >= 2%)
    s1 = df_out[
        (df_out["is_clean_active"] == 1)
        & (df_out["mkt_price"] < df_out["theo_price"])
        & (df_out["discount_pct"] >= 2.0)
    ].sort_values(["discount_pct"], ascending=False).reset_index(drop=True)

    # Screen 2: Market price < 100 & Financially healthy (including Operating Cash Flow > 0)
    s2 = df_out[
        (df_out["is_clean_active"] == 1)
        & (df_out["mkt_price"] < 100.0)
        & (df_out["eps_q1q3"] > 0)
        & (df_out["op_margin_pct"] >= 3.0)
        & (df_out["debt_ratio_pct"] < 55.0)
        & (df_out["current_ratio_pct"] >= 150.0)
        & (df_out["equity_to_cb_bal"] >= 3.0)
        & (df_out["retained_earnings_k"] > 0)
        & (df_out["ocf_ytd_m"] > 0)
    ].sort_values(["fin_score", "ytm_pct"], ascending=[False, False]).reset_index(drop=True)

    # Golden intersection: both Screen 1 (>=2% discount) & Screen 2 (<100 & healthy) & liquid (5d vol >= 10)
    s_both = s2[(s2["discount_pct"] >= 2.0) & (s2["vol_5d"] >= 10)].sort_values(
        ["fin_score", "discount_pct"], ascending=[False, False]
    ).reset_index(drop=True)

    # Save CSVs
    df_out.to_csv(out_dir / "cb_all_20261204.csv", index=False, encoding="utf-8-sig")
    s1.to_csv(out_dir / "cb_screen1_below_theoretical.csv", index=False, encoding="utf-8-sig")
    s2.to_csv(out_dir / "cb_screen2_below_100_healthy.csv", index=False, encoding="utf-8-sig")
    s_both.to_csv(out_dir / "cb_golden_both_screens.csv", index=False, encoding="utf-8-sig")

    # Sync into SQLite taiwan_market.db
    conn = sqlite3.connect(str(base / "taiwan_market.db"))
    try:
        df_out.to_sql("cb_snapshot_20261204", conn, if_exists="replace", index=False)
        conn.execute('CREATE UNIQUE INDEX IF NOT EXISTS "idx_cb_snapshot_pk" ON "cb_snapshot_20261204" ("cb_id")')
        conn.commit()
    finally:
        conn.close()

    # Print summary diagnostics
    active_cnt = int((df_out["is_clean_active"] == 1).sum())
    s1_liq = s1[s1["vol_5d"] >= 10]
    s1_strict_liq = s1[(s1["vol_5d"] >= 10) & (s1["mkt_price"] < s1["theo_price_strict"])]
    s2_both = s2[s2["mkt_price"] < s2["theo_price"]]

    print(f"=== CB Screening Summary (as of {AS_OF_DATE_STR}) ===")
    print(f"Total CBs: {len(df_out)} | Clean Active (T>=0.25y, bal>=50M, non-delist/called): {active_cnt}")
    print(f"Screen 1 (mkt < theo, discount >= 2%): {len(s1)} total | {len(s1_liq)} with 5d vol >= 10 lots | {len(s1_strict_liq)} also < strict theo (cs=3%)")
    print(f"Screen 2 (mkt < 100 & Financially Healthy): {len(s2)} total | {len(s2_both)} ALSO below theoretical price!")

    print("\n=== Top 20 Screen 1: Market < Theoretical Price (5d vol >= 10 lots, sorted by discount%) ===")
    cols1 = ["cb_id", "cb_name", "mkt_price", "theo_price", "theo_price_strict", "discount_pct", "parity", "conv_premium_pct", "vol_used_pct", "years_to_mat", "ytm_pct", "vol_5d", "fin_score"]
    print(s1_liq[cols1].head(20).to_string(index=False))

    print("\n=== Screen 2: Market < 100 & Financially Healthy (ALL qualifying, sorted by fin_score) ===")
    cols2 = ["cb_id", "cb_name", "industry", "mkt_price", "theo_price", "discount_pct", "ytm_pct", "ytp_pct", "years_to_mat", "eps_q1q3", "op_margin_pct", "roe_ann_pct", "debt_ratio_pct", "current_ratio_pct", "equity_to_cb_bal", "rev_ytd_yoy_pct", "vol_5d", "fin_score"]
    print(s2[cols2].to_string(index=False))


if __name__ == "__main__":
    main()
