#!/usr/bin/env python3
"""Fetch latest Taiwan CB snapshot (TPEx), 2026 Q3 financial statements (TWSE/TPEx OpenAPI),
and 1-year underlying stock historical volatility (Yahoo Finance / FinMind fallback).
"""

from __future__ import annotations

import csv
import json
import math
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import numpy as np
import pandas as pd
import requests

HDR = {"User-Agent": "Mozilla/5.0"}
AS_OF_DATE = "20261204"
RECENT_DATES = ["20261130", "20261201", "20261202", "20261203", "20261204"]

OPENAPI_ENDPOINTS = {
    "twse_bs_ci": "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ci",
    "twse_is_ci": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci",
    "twse_bs_fh": "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_fh",
    "twse_is_fh": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_fh",
    "twse_bs_bd": "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_bd",
    "twse_is_bd": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_bd",
    "twse_bs_basi": "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_basi",
    "twse_is_basi": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_basi",
    "twse_bs_ins": "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_ins",
    "twse_is_ins": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ins",
    "twse_bs_mim": "https://openapi.twse.com.tw/v1/opendata/t187ap07_L_mim",
    "twse_is_mim": "https://openapi.twse.com.tw/v1/opendata/t187ap06_L_mim",
    "twse_rev": "https://openapi.twse.com.tw/v1/opendata/t187ap05_L",
    "tpex_bs_ci": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap07_O_ci",
    "tpex_is_ci": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci",
    "tpex_bs_bd": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap07_O_bd",
    "tpex_is_bd": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_bd",
    "tpex_bs_mim": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap07_O_mim",
    "tpex_is_mim": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_mim",
    "tpex_rev": "https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_O",
}


def fetch_tpex_cb_files(raw_dir: Path) -> pd.DataFrame:
    session = requests.Session()
    session.headers.update(HDR)

    # 1. RSdrs001 (CB terms & overview)
    ym = AS_OF_DATE[:6]
    yr = AS_OF_DATE[:4]
    url_info = f"https://www.tpex.org.tw/storage/bond_zone/tradeinfo/cb/{yr}/{ym}/RSdrs001.{AS_OF_DATE}-C.csv"
    r = session.get(url_info, timeout=30)
    r.raise_for_status()
    (raw_dir / f"RSdrs001.{AS_OF_DATE}-C.csv").write_bytes(r.content)

    # Parse CB list to extract underlying stock IDs
    lines = r.content.decode("cp950", errors="ignore").splitlines()
    header = next(csv.reader([l for l in lines if l.startswith("HEADER,")][:1]))[1:]
    body = [row[1:] for row in csv.reader([l for l in lines if l.startswith("BODY,")])]
    df_info = pd.DataFrame(body, columns=header)
    for c in df_info.columns:
        df_info[c] = df_info[c].astype(str).str.strip()
    print(f"Downloaded RSdrs001.{AS_OF_DATE}: {len(df_info)} CBs", flush=True)

    # 2. Recent 5 trading days of RSta0113 (daily trading quotes)
    for d in RECENT_DATES:
        url_q = f"https://www.tpex.org.tw/storage/bond_zone/tradeinfo/cb/{d[:4]}/{d[:6]}/RSta0113.{d}-C.csv"
        rq = session.get(url_q, timeout=30)
        rq.raise_for_status()
        (raw_dir / f"RSta0113.{d}-C.csv").write_bytes(rq.content)
        print(f"Downloaded RSta0113.{d}: {len(rq.content):,} bytes", flush=True)

    return df_info


def fetch_financial_apis(raw_dir: Path) -> tuple[set[str], set[str]]:
    session = requests.Session()
    session.headers.update(HDR)
    twse_codes: set[str] = set()
    tpex_codes: set[str] = set()

    for name, url in OPENAPI_ENDPOINTS.items():
        try:
            r = session.get(url, timeout=30)
            if r.status_code != 200:
                print(f"  [skip] {name}: HTTP {r.status_code}", flush=True)
                continue
            j = r.json()
            if not isinstance(j, list):
                print(f"  [skip] {name}: non-list JSON", flush=True)
                continue
            (raw_dir / f"{name}.json").write_text(json.dumps(j, ensure_ascii=False), encoding="utf-8")
            print(f"  [ok] {name:14s}: {len(j):4d} rows", flush=True)
            for row in j:
                code = str(row.get("公司代號") or row.get("SecuritiesCompanyCode") or "").strip()
                if not code:
                    continue
                if name.startswith("twse_"):
                    twse_codes.add(code)
                else:
                    tpex_codes.add(code)
        except Exception as exc:
            print(f"  [err] {name}: {exc}", flush=True)

    return twse_codes, tpex_codes


def fetch_one_stock_vol(stock_id: str, primary_market: str) -> dict:
    suffixes = (".TW", ".TWO") if primary_market == "TWSE" else (".TWO", ".TW")
    for suf in suffixes:
        sym = f"{stock_id}{suf}"
        for attempt in range(2):
            try:
                r = requests.get(
                    f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
                    params={"range": "1y", "interval": "1d"},
                    headers=HDR,
                    timeout=15,
                )
                if r.status_code != 200:
                    continue
                j = r.json()
                res = j.get("chart", {}).get("result")
                if not res:
                    continue
                quote = res[0].get("indicators", {}).get("quote", [{}])[0]
                closes = [c for c in (quote.get("close") or []) if c is not None and c > 0]
                if len(closes) < 20:
                    continue
                arr = np.array(closes, dtype=float)
                rets = np.diff(np.log(arr))
                hv_60 = float(np.std(rets[-60:], ddof=1) * math.sqrt(252)) if len(rets) >= 20 else np.nan
                hv_120 = float(np.std(rets[-120:], ddof=1) * math.sqrt(252)) if len(rets) >= 40 else hv_60
                hv_250 = float(np.std(rets, ddof=1) * math.sqrt(252))
                return {
                    "stock_id": stock_id,
                    "yf_symbol": sym,
                    "market": "TWSE" if suf == ".TW" else "TPEx",
                    "n_days": len(arr),
                    "last_close": float(arr[-1]),
                    "high_52w": float(arr.max()),
                    "low_52w": float(arr.min()),
                    "hv_60d": round(hv_60, 6),
                    "hv_120d": round(hv_120, 6),
                    "hv_250d": round(hv_250, 6),
                    "source": "yahoo",
                }
            except Exception:
                time.sleep(0.3)

    # Fallback to FinMind TaiwanStockPrice
    try:
        r = requests.get(
            "https://api.finmindtrade.com/api/v4/data",
            params={"dataset": "TaiwanStockPrice", "data_id": stock_id, "start_date": "2025-12-01", "end_date": "2026-12-05"},
            timeout=15,
        )
        data = r.json().get("data", [])
        closes = [float(x["close"]) for x in data if x.get("close") and float(x["close"]) > 0]
        if len(closes) >= 20:
            arr = np.array(closes, dtype=float)
            rets = np.diff(np.log(arr))
            hv_60 = float(np.std(rets[-60:], ddof=1) * math.sqrt(252)) if len(rets) >= 20 else np.nan
            hv_120 = float(np.std(rets[-120:], ddof=1) * math.sqrt(252)) if len(rets) >= 40 else hv_60
            hv_250 = float(np.std(rets, ddof=1) * math.sqrt(252))
            return {
                "stock_id": stock_id,
                "yf_symbol": stock_id,
                "market": primary_market,
                "n_days": len(arr),
                "last_close": float(arr[-1]),
                "high_52w": float(arr.max()),
                "low_52w": float(arr.min()),
                "hv_60d": round(hv_60, 6),
                "hv_120d": round(hv_120, 6),
                "hv_250d": round(hv_250, 6),
                "source": "finmind",
            }
    except Exception:
        pass

    return {
        "stock_id": stock_id,
        "yf_symbol": "",
        "market": primary_market,
        "n_days": 0,
        "last_close": np.nan,
        "high_52w": np.nan,
        "low_52w": np.nan,
        "hv_60d": np.nan,
        "hv_120d": np.nan,
        "hv_250d": np.nan,
        "source": "missing",
    }


def main() -> None:
    t0 = time.time()
    base = Path(__file__).resolve().parent
    raw_dir = base / "cb" / f"raw_{AS_OF_DATE}"
    raw_dir.mkdir(parents=True, exist_ok=True)

    print("[1/3] Fetching TPEx CB files...", flush=True)
    df_info = fetch_tpex_cb_files(raw_dir)

    print("[2/3] Fetching TWSE & TPEx OpenAPI 2026 Q3 financials & Oct revenues...", flush=True)
    twse_codes, tpex_codes = fetch_financial_apis(raw_dir)

    # Extract unique underlying stock IDs (first 4 chars of 5-char CB code)
    cb_ids = df_info["債券代碼"].dropna().astype(str).str.strip().unique().tolist()
    stock_ids = sorted({c[:4] for c in cb_ids if len(c) >= 4})
    print(f"[3/3] Fetching 1-year underlying volatility for {len(stock_ids)} stocks...", flush=True)

    vol_rows = []
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {}
        for sid in stock_ids:
            mkt = "TWSE" if sid in twse_codes else "TPEx"
            futs[ex.submit(fetch_one_stock_vol, sid, mkt)] = sid
        done = 0
        for fut in as_completed(futs):
            vol_rows.append(fut.result())
            done += 1
            if done % 60 == 0 or done == len(stock_ids):
                print(f"  volatility progress: {done}/{len(stock_ids)}", flush=True)

    df_vol = pd.DataFrame(vol_rows).sort_values("stock_id").reset_index(drop=True)
    df_vol.to_csv(raw_dir / "underlying_volatility.csv", index=False)
    n_ok = int((df_vol["n_days"] > 0).sum())
    print(
        f"Done in {time.time() - t0:.1f}s! Volatility fetched: {n_ok}/{len(df_vol)} ({df_vol['source'].value_counts().to_dict()})",
        flush=True,
    )


if __name__ == "__main__":
    main()
