#!/usr/bin/env python3
"""Build compact JSON payload for the mobile PWA dashboard (docs/data/dashboard_data.json).
Works from CSV files alone (for GitHub Actions) or SQLite + CSVs locally.
"""

from __future__ import annotations

import datetime as dt
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd


def clean_val(v):
    if v is None:
        return None
    if isinstance(v, (float, np.floating)):
        if math.isnan(v) or math.isinf(v):
            return None
        return round(float(v), 4)
    if isinstance(v, (int, np.integer)):
        return int(v)
    return str(v)


def main() -> None:
    base = Path(__file__).resolve().parent
    cb_dir = base / "cb"
    out_dir = base / "docs" / "data"
    out_dir.mkdir(parents=True, exist_ok=True)

    # Pick latest cb_all_*.csv
    cb_all_files = sorted(cb_dir.glob("cb_all_*.csv"))
    if not cb_all_files:
        raise FileNotFoundError("No cb/cb_all_*.csv found")
    cb_all_path = cb_all_files[-1]
    as_of_compact = cb_all_path.stem.replace("cb_all_", "")
    as_of_date = f"{as_of_compact[:4]}-{as_of_compact[4:6]}-{as_of_compact[6:8]}"

    all_df = pd.read_csv(cb_all_path, dtype={"cb_id": str, "stock_id": str})
    s1_ids = set(pd.read_csv(cb_dir / "cb_screen1_below_theoretical.csv", dtype={"cb_id": str})["cb_id"])
    s2_ids = set(pd.read_csv(cb_dir / "cb_screen2_below_100_healthy.csv", dtype={"cb_id": str})["cb_id"])
    golden_ids = set(pd.read_csv(cb_dir / "cb_golden_both_screens.csv", dtype={"cb_id": str})["cb_id"])
    cbas_path = cb_dir / "cb_screen3_cbas_undervalued.csv"
    cbas_cheap_ids = set(pd.read_csv(cbas_path, dtype={"cb_id": str})["cb_id"]) if cbas_path.exists() else set()
    atm_path = cb_dir / "cb_screen4_atm_undervalued.csv"
    atm_cheap_ids = set(pd.read_csv(atm_path, dtype={"cb_id": str})["cb_id"]) if atm_path.exists() else set()

    # Identify OCF-negative dropped CBs
    old_s2_ids = set(
        all_df[
            (all_df["is_clean_active"] == 1)
            & (all_df["mkt_price"] < 100.0)
            & (all_df["eps_q1q3"] > 0)
            & (all_df["op_margin_pct"] >= 3.0)
            & (all_df["debt_ratio_pct"] < 55.0)
            & (all_df["current_ratio_pct"] >= 150.0)
            & (all_df["equity_to_cb_bal"] >= 3.0)
            & (all_df["retained_earnings_k"] > 0)
        ]["cb_id"]
    )
    dropped_ocf_ids = old_s2_ids - s2_ids

    cb_cols = [
        "cb_id", "cb_name", "stock_id", "market", "industry",
        "mkt_price", "price_source", "vol_today", "vol_5d",
        "stock_price", "conv_price", "parity", "conv_premium_pct",
        "theo_price", "theo_price_strict", "bond_floor",
        "discount_pts", "discount_pct", "discount_strict_pct",
        "vol_used_pct", "hv_250d_pct",
        "conv_start_date", "in_lockup", "maturity_date", "years_to_mat",
        "put_end_date", "put_price", "ytm_pct", "ytp_pct",
        "rem_bal_m", "rem_bal_pct", "fin_period",
        "eps_q1q3", "op_margin_pct", "net_margin_pct", "roe_ann_pct",
        "debt_ratio_pct", "current_ratio_pct", "equity_to_cb_bal",
        "ocf_ytd_m", "fcf_ytd_m", "cash_end_m", "cash_to_cb_bal",
        "rev_oct_yoy_pct", "rev_ytd_yoy_pct", "fin_score", "is_clean_active",
        "cbas_years", "cbas_strike_par", "cbas_swap_rate_pct", "cbas_bond_floor",
        "cbas_raw_premium", "cbas_mkt_price", "cbas_below_bond_floor",
        "cbas_theo_base", "cbas_theo_cons", "cbas_vol_cons_pct",
        "cbas_disc_pts", "cbas_disc_pct", "cbas_disc_cons_pct",
        "cbas_iv_pct", "cbas_iv_hv_ratio", "cbas_leverage", "cbas_breakeven_pct",
        "atm_dist_pct", "is_atm_band",
    ]

    cbs = []
    for _, r in all_df.iterrows():
        rec = {c: clean_val(r[c]) for c in cb_cols if c in all_df.columns}
        cid = str(r["cb_id"])
        rec["is_s1"] = 1 if cid in s1_ids else 0
        rec["is_s2"] = 1 if cid in s2_ids else 0
        rec["is_golden"] = 1 if cid in golden_ids else 0
        rec["is_ocf_dropped"] = 1 if cid in dropped_ocf_ids else 0
        rec["is_cbas_cheap"] = 1 if cid in cbas_cheap_ids else 0
        rec["is_atm_cheap"] = 1 if cid in atm_cheap_ids else 0
        cbs.append(rec)

    # Sort default order: golden first, then fin_score desc, discount desc
    cbs.sort(
        key=lambda x: (
            -(x["is_golden"] or 0),
            -(x["is_s2"] or 0),
            -(x["fin_score"] if x["fin_score"] is not None else -1),
            -(x["discount_pct"] if x["discount_pct"] is not None else -999),
        )
    )

    # --- Market & Settlement Volatility Section ---
    taiex_df = pd.read_csv(base / "index" / "TAIEX_price.csv", dtype={"date": str}).sort_values("date")
    settle_day_df = pd.read_csv(base / "trading_day_settlement.csv", dtype={"date": str})
    cal_df = pd.read_csv(base / "settlement_calendar.csv", dtype={"contract_date": str})

    taiex_df["prev_close"] = taiex_df["close"].shift(1)
    taiex_df["co_pts"] = taiex_df["close"] - taiex_df["open"]
    taiex_df["co_pct"] = taiex_df["co_pts"] / taiex_df["open"] * 100.0
    taiex_df["cc_pts"] = taiex_df["close"] - taiex_df["prev_close"]
    taiex_df["cc_pct"] = taiex_df["cc_pts"] / taiex_df["prev_close"] * 100.0
    taiex_df["hl_pts"] = taiex_df["max"] - taiex_df["min"]
    taiex_df["hl_pct"] = taiex_df["hl_pts"] / taiex_df["open"] * 100.0
    taiex_df["ho_pts"] = taiex_df["max"] - taiex_df["open"]
    taiex_df["ol_pts"] = taiex_df["open"] - taiex_df["min"]

    m = taiex_df.merge(settle_day_df, on="date", how="inner")
    m["year"] = m["date"].str[:4].astype(int)
    m["is_wed_any"] = ((m["is_monthly_settlement_day"] == 1) | (m["is_weekly_wed_settlement_day"] == 1)).astype(int)
    m["is_any_settle"] = (
        (m["is_monthly_settlement_day"] == 1)
        | (m["is_weekly_wed_settlement_day"] == 1)
        | (m["is_weekly_fri_settlement_day"] == 1)
    ).astype(int)

    m26 = m[m["year"] == 2026].copy()
    latest_row = taiex_df.iloc[-1]
    latest_date = str(latest_row["date"])
    latest_close = round(float(latest_row["close"]), 2)
    latest_spread = round(float(latest_row["spread"]), 2)

    def sigma_stats(sub: pd.DataFrame, label: str) -> dict:
        co_sd_p = float(sub["co_pts"].std(ddof=1))
        co_sd_pct = float(sub["co_pct"].std(ddof=1))
        cc_sd_p = float(sub["cc_pts"].std(ddof=1))
        cc_sd_pct = float(sub["cc_pct"].std(ddof=1))
        return {
            "label": label,
            "n": int(len(sub)),
            "hl_mean_pts": round(float(sub["hl_pts"].mean()), 1),
            "hl_med_pts": round(float(sub["hl_pts"].median()), 1),
            "hl_mean_pct": round(float(sub["hl_pct"].mean()), 2),
            "co_1s_pts": round(co_sd_p, 1),
            "co_1s_pct": round(co_sd_pct, 2),
            "cc_1s_pts": round(cc_sd_p, 1),
            "cc_1s_pct": round(cc_sd_pct, 2),
            "ho_p95_pts": round(float(sub["ho_pts"].quantile(0.95)), 0),
            "ol_p95_pts": round(float(sub["ol_pts"].quantile(0.95)), 0),
            "ol_max_pts": round(float(sub["ol_pts"].max()), 0),
        }

    vol_summary_2026 = [
        sigma_stats(m26[m26["is_any_settle"] == 1], "2026 全部結算日"),
        sigma_stats(m26[m26["is_monthly_settlement_day"] == 1], "2026 月結算"),
        sigma_stats(m26[m26["is_wed_any"] == 1], "2026 週三結算(含月)"),
        sigma_stats(m26[m26["is_weekly_fri_settlement_day"] == 1], "2026 週五結算"),
        sigma_stats(m26[m26["is_any_settle"] == 0], "2026 非結算日(對照)"),
    ]

    # Latest TX & TXO institutional net OI
    tx_inst = pd.read_csv(base / "futures" / "TX_inst.csv", dtype={"date": str})
    tx_latest_d = tx_inst["date"].max()
    tx_inst_latest = []
    for _, r in tx_inst[tx_inst["date"] == tx_latest_d].iterrows():
        net_oi = int(r["long_open_interest_balance_volume"]) - int(r["short_open_interest_balance_volume"])
        net_deal = int(r["long_deal_volume"]) - int(r["short_deal_volume"])
        tx_inst_latest.append(
            {
                "investor": str(r["institutional_investors"]),
                "net_deal": net_deal,
                "net_oi": net_oi,
            }
        )

    txo_inst = pd.read_csv(base / "options" / "TXO_inst.csv", dtype={"date": str})
    txo_latest_d = txo_inst["date"].max()
    txo_inst_latest = []
    for _, r in txo_inst[txo_inst["date"] == txo_latest_d].iterrows():
        net_oi = int(r["long_open_interest_balance_volume"]) - int(r["short_open_interest_balance_volume"])
        net_amt = int(r["long_open_interest_balance_amount"]) - int(r["short_open_interest_balance_amount"])
        txo_inst_latest.append(
            {
                "call_put": str(r["call_put"]),
                "investor": str(r["institutional_investors"]),
                "net_oi": net_oi,
                "net_amt_k": net_amt,
            }
        )

    # Upcoming & 2026 monthly settlements
    upcoming = cal_df[cal_df["is_settled"] == 0].sort_values("settlement_date").head(8)
    upcoming_list = [
        {
            "contract_date": str(r["contract_date"]),
            "contract_type": str(r["contract_type"]),
            "settlement_date": str(r["settlement_date"]),
            "products": str(r["products"]),
        }
        for _, r in upcoming.iterrows()
    ]

    monthly_2026 = cal_df[(cal_df["contract_type"] == "monthly") & (cal_df["contract_date"].str.startswith("2026"))].sort_values("contract_date")
    monthly_2026_list = [
        {
            "contract_date": str(r["contract_date"]),
            "scheduled_date": str(r["scheduled_date"]),
            "settlement_date": str(r["settlement_date"]),
            "is_settled": int(r["is_settled"]),
            "is_postponed": int(r["is_postponed"]),
        }
        for _, r in monthly_2026.iterrows()
    ]

    # Recent 10 TAIEX trading days
    recent_taiex = [
        {
            "date": str(r["date"]),
            "open": round(float(r["open"]), 2),
            "high": round(float(r["max"]), 2),
            "low": round(float(r["min"]), 2),
            "close": round(float(r["close"]), 2),
            "spread": round(float(r["spread"]), 2),
        }
        for _, r in taiex_df.tail(10).iloc[::-1].iterrows()
    ]

    # Curated 2026 TXO Spread Backtest Summary (verified from 2026 real TXO data, cost=3pt)
    spread_backtest_2026 = [
        {"strategy": "1DTE Bull Put (最優)", "dist": "0.25σ", "width": 300, "n": 93, "cred": 95.2, "risk": 204.8, "win": 68.8, "avg_net": 21.9, "tot_net": 2038, "roc": 10.7, "pf": 1.51},
        {"strategy": "1DTE Bull Put (高週轉)", "dist": "0.25σ", "width": 200, "n": 93, "cred": 67.7, "risk": 132.3, "win": 68.8, "avg_net": 13.5, "tot_net": 1258, "roc": 10.2, "pf": 1.42},
        {"strategy": "1DTE Bull Put (穩健)", "dist": "0.50σ", "width": 300, "n": 95, "cred": 67.0, "risk": 233.0, "win": 78.9, "avg_net": 7.5, "tot_net": 713, "roc": 3.2, "pf": 1.18},
        {"strategy": "1DTE Bull Put (月結算)", "dist": "0.50σ", "width": 300, "n": 11, "cred": 53.0, "risk": 247.0, "win": 90.9, "avg_net": 45.1, "tot_net": 496, "roc": 18.3, "pf": 15.13},
        {"strategy": "1DTE Bull Put (週三週選)", "dist": "0.25σ", "width": 300, "n": 36, "cred": 94.4, "risk": 205.6, "win": 72.2, "avg_net": 36.3, "tot_net": 1306, "roc": 17.7, "pf": 2.12},
        {"strategy": "1DTE Bull Put (1σ太遠)", "dist": "1.00σ", "width": 300, "n": 93, "cred": 30.0, "risk": 270.0, "win": 87.1, "avg_net": -7.4, "tot_net": -686, "roc": -2.7, "pf": 0.75},
        {"strategy": "1DTE Bear Call (全年盲賣)", "dist": "0.25σ", "width": 300, "n": 94, "cred": 72.5, "risk": 227.5, "win": 63.8, "avg_net": -16.4, "tot_net": -1543, "roc": -7.2, "pf": 0.72},
        {"strategy": "1DTE Bear Call (Q4空頭)", "dist": "0.50σ", "width": 300, "n": 18, "cred": 57.7, "risk": 242.3, "win": 83.3, "avg_net": 20.0, "tot_net": 360, "roc": 8.3, "pf": 2.10},
        {"strategy": "0DTE Bear Call (遠價外)", "dist": "1.25σ", "width": 200, "n": 30, "cred": 9.8, "risk": 190.2, "win": 93.3, "avg_net": 5.7, "tot_net": 172, "roc": 3.0, "pf": 5.49},
    ]

    payload = {
        "meta": {
            "as_of_date": as_of_date,
            "market_date": latest_date,
            "generated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
            "taiex_close": latest_close,
            "taiex_spread": latest_spread,
            "counts": {
                "total": len(cbs),
                "active": int((all_df["is_clean_active"] == 1).sum()),
                "s1": len(s1_ids),
                "s2": len(s2_ids),
                "golden": len(golden_ids),
                "ocf_dropped": len(dropped_ocf_ids),
                "cbas_cheap": len(cbas_cheap_ids),
                "atm_cheap": len(atm_cheap_ids),
            },
        },
        "cbs": cbs,
        "market": {
            "recent_taiex": recent_taiex,
            "tx_inst_date": tx_latest_d,
            "tx_inst": tx_inst_latest,
            "txo_inst_date": txo_latest_d,
            "txo_inst": txo_inst_latest,
            "vol_summary_2026": vol_summary_2026,
            "upcoming_settlements": upcoming_list,
            "monthly_2026": monthly_2026_list,
            "spread_backtest_2026": spread_backtest_2026,
        },
    }

    out_path = out_dir / "dashboard_data.json"
    out_path.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"Built {out_path}: {out_path.stat().st_size / 1024:.1f} KB ({len(cbs)} CBs)")


if __name__ == "__main__":
    main()
