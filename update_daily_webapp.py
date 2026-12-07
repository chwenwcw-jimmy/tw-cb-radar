#!/usr/bin/env python3
"""Daily post-market updater for GitHub Actions & local refreshes.
1. Finds the latest available TPEx CB trading day (gracefully skips holidays/weekends).
2. Fetches latest TPEx RSdrs001 + recent 5 trading days of RSta0113, TWSE/TPEx OpenAPI
   financials & revenues, underlying 1Y historical volatility, and FinMind OCF.
3. Incrementally updates TAIEX_price.csv, TX_inst.csv, TXO_inst.csv (last 14 days).
4. Re-runs CB theoretical pricing, screening, and rebuilds docs/data/dashboard_data.json.
"""

from __future__ import annotations

import datetime as dt
import os
import subprocess
import sys
import time
from pathlib import Path

import pandas as pd
import requests

import analyze_cb_screening as analyzer
import fetch_cb_screening_data as fetcher

HDR = {"User-Agent": "Mozilla/5.0"}


def find_recent_tpex_dates(max_days: int = 5, lookback: int = 20) -> list[str]:
    session = requests.Session()
    session.headers.update(HDR)
    found: list[str] = []
    today = dt.date.today()
    for offset in range(lookback):
        d = today - dt.timedelta(days=offset)
        if d.weekday() >= 5:
            continue
        ds = d.strftime("%Y%m%d")
        url = f"https://www.tpex.org.tw/storage/bond_zone/tradeinfo/cb/{ds[:4]}/{ds[:6]}/RSdrs001.{ds}-C.csv"
        try:
            r = session.get(url, timeout=15)
            if r.status_code == 200 and r.content[:6] == b"TITLE,":
                found.append(ds)
                if len(found) >= max_days:
                    break
        except Exception:
            pass
    return sorted(found)


def incremental_update_market_csvs(base: Path) -> None:
    start = (dt.date.today() - dt.timedelta(days=14)).isoformat()
    end = dt.date.today().isoformat()
    token = os.environ.get("FINMIND_TOKEN") or None
    session = requests.Session()

    jobs = [
        ("TaiwanStockPrice", "TAIEX", base / "index" / "TAIEX_price.csv", ["date", "stock_id"]),
        ("TaiwanFuturesInstitutionalInvestors", "TX", base / "futures" / "TX_inst.csv", ["date", "futures_id", "institutional_investors"]),
        ("TaiwanOptionInstitutionalInvestors", "TXO", base / "options" / "TXO_inst.csv", ["date", "option_id", "call_put", "institutional_investors"]),
    ]
    for dataset, data_id, path, keys in jobs:
        if not path.exists():
            continue
        params = {"dataset": dataset, "data_id": data_id, "start_date": start, "end_date": end}
        if token:
            params["token"] = token
        try:
            r = session.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=30)
            rows = r.json().get("data", [])
            if not rows:
                continue
            old_df = pd.read_csv(path, dtype={"date": str})
            new_df = pd.DataFrame(rows)
            for c in old_df.columns:
                if c not in new_df.columns:
                    new_df[c] = pd.NA
            merged = pd.concat([old_df, new_df[old_df.columns]], ignore_index=True)
            merged = merged.drop_duplicates(subset=keys, keep="last").sort_values(keys).reset_index(drop=True)
            merged.to_csv(path, index=False)
            print(f"Updated {path.name}: {len(merged)} rows (latest={merged['date'].max()})", flush=True)
        except Exception as exc:
            print(f"[warn] Could not update {path.name}: {exc}", flush=True)


def fetch_ocf_for_candidates(cb_dir: Path, raw_dir: Path, as_of_compact: str) -> None:
    s1 = pd.read_csv(cb_dir / "cb_screen1_below_theoretical.csv", dtype={"cb_id": str, "stock_id": str})
    all_df = pd.read_csv(cb_dir / f"cb_all_{as_of_compact}.csv", dtype={"cb_id": str, "stock_id": str})
    cand_s2 = all_df[
        (all_df["is_clean_active"] == 1)
        & (all_df["mkt_price"] < 100.0)
        & (all_df["eps_q1q3"] > 0)
        & (all_df["op_margin_pct"] >= 3.0)
        & (all_df["debt_ratio_pct"] < 55.0)
        & (all_df["current_ratio_pct"] >= 150.0)
        & (all_df["equity_to_cb_bal"] >= 3.0)
        & (all_df["retained_earnings_k"] > 0)
    ]
    sids = sorted(set(cand_s2["stock_id"]).union(set(s1[s1["vol_5d"] >= 10].head(30)["stock_id"])))
    session = requests.Session()
    token = os.environ.get("FINMIND_TOKEN") or None
    yr_start = f"{dt.date.today().year}-01-01"
    rows = []
    for sid in sids:
        params = {"dataset": "TaiwanStockCashFlowsStatement", "data_id": sid, "start_date": yr_start}
        if token:
            params["token"] = token
        try:
            r = session.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=20)
            data = r.json().get("data", [])
            by_date: dict[str, dict] = {}
            for item in data:
                d, t, v = item.get("date"), item.get("type"), item.get("value")
                if d and t:
                    by_date.setdefault(d, {})[t] = v
            dates = sorted(by_date.keys())
            latest_d = dates[-1] if dates else None
            dmap = by_date.get(latest_d, {}) if latest_d else {}
            ocf = dmap.get("CashFlowsFromOperatingActivities")
            if ocf is None:
                ocf = dmap.get("NetCashInflowFromOperatingActivities")
            capex = dmap.get("PropertyAndPlantAndEquipment", 0.0) or 0.0
            cash_end = dmap.get("CashBalancesEndOfPeriod")
            rows.append(
                {
                    "stock_id": sid,
                    "cf_date": latest_d or "",
                    "ocf_ytd_ntd": ocf,
                    "ocf_q3_ntd": None,
                    "capex_ytd_ntd": capex if ocf is not None else None,
                    "fcf_ytd_ntd": (ocf + capex) if ocf is not None else None,
                    "cash_end_ntd": cash_end,
                }
            )
        except Exception:
            pass
        time.sleep(0.15)
    pd.DataFrame(rows).to_csv(raw_dir / "cb_cashflow_2026q3.csv", index=False)
    print(f"Fetched OCF for {len(rows)} stocks", flush=True)


def main() -> int:
    base = Path(__file__).resolve().parent
    recent_dates = find_recent_tpex_dates(max_days=5)
    if not recent_dates:
        print("No TPEx CB files found in lookback window; skipping update.")
        return 0

    latest = recent_dates[-1]
    print(f"Latest TPEx CB trading date: {latest} (5-day window: {recent_dates})", flush=True)

    # Point fetcher & analyzer dynamically to the latest date
    fetcher.AS_OF_DATE = latest
    fetcher.RECENT_DATES = recent_dates
    fetcher.main()

    analyzer.AS_OF_DATE_STR = f"{latest[:4]}-{latest[4:6]}-{latest[6:8]}"
    analyzer.AS_OF_DATE = dt.date(int(latest[:4]), int(latest[4:6]), int(latest[6:8]))
    analyzer.RECENT_DATES = recent_dates

    # Patch analyzer raw/output filename dynamically via helper pass
    raw_dir = base / "cb" / f"raw_{latest}"
    # Pass 1: run screening without OCF to identify candidate stocks
    run_analyzer_for_date(base, raw_dir, latest)
    # Pass 2: fetch OCF for candidates & re-run screening with OCF > 0
    fetch_ocf_for_candidates(base / "cb", raw_dir, latest)
    run_analyzer_for_date(base, raw_dir, latest)

    # Pass 3: compute CBAS theoretical prices, IV, and undervalued screen
    subprocess.run([sys.executable, str(base / "analyze_cbas_screening.py")], check=True)

    # Update TAIEX / TX / TXO inst CSVs
    incremental_update_market_csvs(base)

    # Rebuild mobile PWA JSON
    subprocess.run([sys.executable, str(base / "build_webapp_data.py")], check=True)
    return 0


def run_analyzer_for_date(base: Path, raw_dir: Path, latest: str) -> None:
    """Invoke analyze_cb_screening.py against dynamic latest date directory."""
    src = (base / "analyze_cb_screening.py").read_text(encoding="utf-8")
    patched = (
        src.replace('AS_OF_DATE_STR = "2026-12-04"', f'AS_OF_DATE_STR = "{latest[:4]}-{latest[4:6]}-{latest[6:8]}"')
        .replace("AS_OF_DATE = dt.date(2026, 12, 4)", f"AS_OF_DATE = dt.date({int(latest[:4])}, {int(latest[4:6])}, {int(latest[6:8])})")
        .replace('RECENT_DATES = ["20261130", "20261201", "20261202", "20261203", "20261204"]', f"RECENT_DATES = {analyzer.RECENT_DATES!r}")
        .replace('raw_20261204', f'raw_{latest}')
        .replace('RSdrs001.20261204-C.csv', f'RSdrs001.{latest}-C.csv')
        .replace('cb_all_20261204.csv', f'cb_all_{latest}.csv')
        .replace('cb_snapshot_20261204', f'cb_snapshot_{latest}')
    )
    ns: dict = {"__file__": str(base / "analyze_cb_screening.py")}
    exec(compile(patched, "analyze_cb_screening_dynamic.py", "exec"), ns)
    ns["main"]()


if __name__ == "__main__":
    raise SystemExit(main())
