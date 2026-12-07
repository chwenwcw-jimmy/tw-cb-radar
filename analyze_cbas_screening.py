#!/usr/bin/env python3
"""Taiwan CBAS (Convertible Bond Asset Swap Option) Valuation & Undervalued Screener.

Methodology:
1. Effective CBAS term & strike:
   - If the CB has a future puttable date (put_price >= 100), CBAS brokers typically
     strip the bond to the nearest put date with strike = put_price.
   - Otherwise, stripped to maturity date with strike = 100.0.
2. Implied Market CBAS Premium (百元報價):
   - Fixed-income bond floor: B_swap = strike / (1 + r_swap)^T_cbas
     where r_swap is tiered by issuer financial score (2.4% / 2.8% / 3.5% / 4.8%).
   - Market CBAS price (per 100 par) = (CB_mkt_price - B_swap) + fee_spread (0.50 pt).
   - Flags CBs where CB_mkt_price <= B_swap (buying spot CB directly is even cheaper than CBAS).
3. CBAS Theoretical Option Value (CRR 100-step Binomial Tree):
   - Prices the embedded American call option on (100 / conv_price) shares with
     total strike = strike_par, maturity = T_cbas, respecting lockup (conv_start_date).
   - Computes BOTH:
     a) Base theoretical price (250d HV, winsorized 15%..70%)
     b) Conservative theoretical price (0.8 * min(hv_120d, hv_250d), winsorized 15%..50%)
4. CBAS Implied Volatility (IV) via Bisection:
   - Solves for sigma such that CRR_option_value(sigma) == cbas_mkt_price.
   - Computes IV / HV ratio (lower => cheaper option!).
5. Practical CBAS Trading Metrics:
   - Effective leverage = parity / cbas_mkt_price
   - Breakeven stock rally % = (conv_price * (strike_par + cbas_mkt_price) / 100 - spot) / spot
"""

from __future__ import annotations

import datetime as dt
import math
import sqlite3
from pathlib import Path

import numpy as np
import pandas as pd

RF_RATE = 0.015
FEE_SPREAD = 0.50  # typical broker CBAS stripping spread / fee in points (per 100 par)
VOL_FLOOR = 0.15
VOL_CAP_BASE = 0.70
VOL_CAP_CONS = 0.50


def parse_ymd(val) -> dt.date | None:
    if val is None or (isinstance(val, float) and math.isnan(val)):
        return None
    s = str(val).strip()
    if not s:
        return None
    for fmt in ("%Y/%m/%d", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def crr_cbas_option_price(
    spot: float,
    conv_price: float,
    strike_par: float,
    t_opt: float,
    vol: float,
    rf: float = RF_RATE,
    t_conv_start: float = 0.0,
    n_steps: int = 100,
) -> float:
    """CRR binomial tree value of a CBAS call option (per 100 par).
    Holder has the right (after t_conv_start) to pay `strike_par` to receive
    (100 / conv_price) shares of underlying stock, up to expiry `t_opt`.
    """
    if not (spot > 0 and conv_price > 0 and strike_par > 0 and t_opt > 0 and vol > 0):
        return np.nan

    cr = 100.0 / conv_price
    dt_step = t_opt / n_steps
    u = math.exp(vol * math.sqrt(dt_step))
    d = 1.0 / u
    disc = math.exp(-rf * dt_step)
    p = (math.exp(rf * dt_step) - d) / (u - d)
    p = min(max(p, 0.0), 1.0)
    q = 1.0 - p
    conv_start_step = int(math.ceil(max(0.0, t_conv_start) / dt_step))

    j = np.arange(n_steps + 1)
    s_term = spot * (u ** (n_steps - j)) * (d ** j)
    vals = np.maximum(0.0, cr * s_term - strike_par)

    for i in range(n_steps - 1, -1, -1):
        vals = disc * (p * vals[:-1] + q * vals[1:])
        if i >= conv_start_step:
            jj = np.arange(i + 1)
            s_i = spot * (u ** (i - jj)) * (d ** jj)
            exercise = np.maximum(0.0, cr * s_i - strike_par)
            vals = np.maximum(vals, exercise)

    return float(vals[0])


def solve_cbas_iv(
    mkt_opt_price: float,
    spot: float,
    conv_price: float,
    strike_par: float,
    t_opt: float,
    t_conv_start: float = 0.0,
) -> float:
    """Solve for implied volatility (%) matching mkt_opt_price via bisection."""
    if not (mkt_opt_price > 0 and spot > 0 and conv_price > 0 and t_opt > 0.05):
        return np.nan

    intrinsic = max(0.0, (100.0 / conv_price) * spot - strike_par)
    if mkt_opt_price <= intrinsic + 0.05:
        return 0.0  # Priced at or below intrinsic (zero/negative time value!)

    lo, hi = 0.01, 2.50
    v_lo = crr_cbas_option_price(spot, conv_price, strike_par, t_opt, lo, RF_RATE, t_conv_start, n_steps=60)
    if mkt_opt_price <= v_lo:
        return round(lo * 100.0, 2)
    v_hi = crr_cbas_option_price(spot, conv_price, strike_par, t_opt, hi, RF_RATE, t_conv_start, n_steps=60)
    if mkt_opt_price >= v_hi:
        return round(hi * 100.0, 2)

    for _ in range(28):
        mid = 0.5 * (lo + hi)
        v_mid = crr_cbas_option_price(spot, conv_price, strike_par, t_opt, mid, RF_RATE, t_conv_start, n_steps=60)
        if v_mid < mkt_opt_price:
            lo = mid
        else:
            hi = mid
    return round(0.5 * (lo + hi) * 100.0, 2)


def tier_swap_rate(fin_score: float | None) -> float:
    if fin_score is None or pd.isna(fin_score):
        return 0.035
    if fin_score >= 80:
        return 0.024
    if fin_score >= 60:
        return 0.028
    if fin_score >= 40:
        return 0.035
    return 0.048


def run_cbas_analysis(base: Path) -> None:
    cb_dir = base / "cb"
    cb_all_files = sorted(cb_dir.glob("cb_all_*.csv"))
    if not cb_all_files:
        raise FileNotFoundError("No cb/cb_all_*.csv found")
    cb_all_path = cb_all_files[-1]
    as_of_compact = cb_all_path.stem.replace("cb_all_", "")
    as_of_date = dt.date(int(as_of_compact[:4]), int(as_of_compact[4:6]), int(as_of_compact[6:8]))

    df = pd.read_csv(cb_all_path, dtype={"cb_id": str, "stock_id": str})

    # Also load hv_120d from raw volatility file if available
    vol_path = cb_dir / f"raw_{as_of_compact}" / "underlying_volatility.csv"
    hv120_map: dict[str, float] = {}
    if vol_path.exists():
        vdf = pd.read_csv(vol_path, dtype={"stock_id": str})
        for _, vr in vdf.iterrows():
            if pd.notna(vr.get("hv_120d")):
                hv120_map[str(vr["stock_id"])] = float(vr["hv_120d"])

    cbas_cols: dict[str, list] = {
        "cbas_years": [],
        "cbas_strike_par": [],
        "cbas_swap_rate_pct": [],
        "cbas_bond_floor": [],
        "cbas_raw_premium": [],
        "cbas_mkt_price": [],
        "cbas_below_bond_floor": [],
        "cbas_theo_base": [],
        "cbas_theo_cons": [],
        "cbas_vol_cons_pct": [],
        "cbas_disc_pts": [],
        "cbas_disc_pct": [],
        "cbas_disc_cons_pct": [],
        "cbas_iv_pct": [],
        "cbas_iv_hv_ratio": [],
        "cbas_leverage": [],
        "cbas_breakeven_pct": [],
    }

    for _, r in df.iterrows():
        t_mat = r.get("years_to_mat")
        t_put = r.get("years_to_put")
        put_p = r.get("put_price", 0.0)
        spot = r.get("stock_price")
        conv_p = r.get("conv_price")
        mkt_cb = r.get("mkt_price")
        fin_s = r.get("fin_score")
        hv250 = (r.get("hv_250d_pct") / 100.0) if pd.notna(r.get("hv_250d_pct")) else np.nan
        hv120 = hv120_map.get(str(r["stock_id"]), hv250)
        d_cs = parse_ymd(r.get("conv_start_date"))
        t_cs = max(0.0, (d_cs - as_of_date).days / 365.0) if d_cs else 0.0

        # Effective CBAS term (use put date if puttable and before maturity)
        if pd.notna(t_put) and t_put > 0.05 and pd.notna(put_p) and put_p >= 100.0 and (pd.isna(t_mat) or t_put < t_mat):
            t_cbas = float(t_put)
            strike_par = float(put_p)
        elif pd.notna(t_mat) and t_mat > 0.05:
            t_cbas = float(t_mat)
            strike_par = 100.0
        else:
            t_cbas = np.nan
            strike_par = 100.0

        r_swap = tier_swap_rate(fin_s)
        if pd.isna(t_cbas) or pd.isna(spot) or pd.isna(conv_p) or pd.isna(mkt_cb) or r.get("is_exchangeable") == 1:
            for k in cbas_cols:
                cbas_cols[k].append(np.nan if k != "cbas_below_bond_floor" else 0)
            continue

        b_swap = strike_par / ((1.0 + r_swap) ** t_cbas)
        raw_prem = float(mkt_cb) - b_swap
        below_bf = 1 if raw_prem <= 0 else 0
        # Estimated practical CBAS quote (with 0.50 broker fee; floored at 1.0 if raw_prem <= 0.5)
        cbas_mkt = max(1.0, raw_prem + FEE_SPREAD)

        # Base vol (same as CB model: hv250 winsorized 15%..70%)
        vol_base = min(max(float(hv250), VOL_FLOOR), VOL_CAP_BASE) if pd.notna(hv250) else np.nan
        # Conservative vol: 0.8 * min(hv120, hv250), winsorized 15%..50%
        hv_min = np.nanmin([hv120, hv250]) if (pd.notna(hv120) or pd.notna(hv250)) else np.nan
        vol_cons = min(max(float(hv_min) * 0.80, VOL_FLOOR), VOL_CAP_CONS) if pd.notna(hv_min) else np.nan

        theo_base = crr_cbas_option_price(float(spot), float(conv_p), strike_par, t_cbas, vol_base, RF_RATE, t_cs) if pd.notna(vol_base) else np.nan
        theo_cons = crr_cbas_option_price(float(spot), float(conv_p), strike_par, t_cbas, vol_cons, RF_RATE, t_cs) if pd.notna(vol_cons) else np.nan

        disc_pts = (theo_base - cbas_mkt) if pd.notna(theo_base) else np.nan
        disc_pct = ((theo_base - cbas_mkt) / theo_base * 100.0) if (pd.notna(theo_base) and theo_base > 0.5) else np.nan
        disc_cons_pct = ((theo_cons - cbas_mkt) / theo_cons * 100.0) if (pd.notna(theo_cons) and theo_cons > 0.5) else np.nan

        # Implied volatility from estimated CBAS market quote
        iv_pct = solve_cbas_iv(cbas_mkt, float(spot), float(conv_p), strike_par, t_cbas, t_cs)
        iv_hv_ratio = (iv_pct / (vol_base * 100.0)) if (pd.notna(iv_pct) and pd.notna(vol_base) and vol_base > 0) else np.nan

        parity = (100.0 / float(conv_p)) * float(spot)
        leverage = parity / cbas_mkt if cbas_mkt > 0 else np.nan
        breakeven_stock = float(conv_p) * ((strike_par + cbas_mkt) / 100.0)
        breakeven_pct = (breakeven_stock / float(spot) - 1.0) * 100.0 if spot > 0 else np.nan

        cbas_cols["cbas_years"].append(round(t_cbas, 3))
        cbas_cols["cbas_strike_par"].append(round(strike_par, 2))
        cbas_cols["cbas_swap_rate_pct"].append(round(r_swap * 100.0, 2))
        cbas_cols["cbas_bond_floor"].append(round(b_swap, 2))
        cbas_cols["cbas_raw_premium"].append(round(raw_prem, 2))
        cbas_cols["cbas_mkt_price"].append(round(cbas_mkt, 2))
        cbas_cols["cbas_below_bond_floor"].append(below_bf)
        cbas_cols["cbas_theo_base"].append(round(theo_base, 2) if pd.notna(theo_base) else np.nan)
        cbas_cols["cbas_theo_cons"].append(round(theo_cons, 2) if pd.notna(theo_cons) else np.nan)
        cbas_cols["cbas_vol_cons_pct"].append(round(vol_cons * 100.0, 2) if pd.notna(vol_cons) else np.nan)
        cbas_cols["cbas_disc_pts"].append(round(disc_pts, 2) if pd.notna(disc_pts) else np.nan)
        cbas_cols["cbas_disc_pct"].append(round(disc_pct, 2) if pd.notna(disc_pct) else np.nan)
        cbas_cols["cbas_disc_cons_pct"].append(round(disc_cons_pct, 2) if pd.notna(disc_cons_pct) else np.nan)
        cbas_cols["cbas_iv_pct"].append(iv_pct)
        cbas_cols["cbas_iv_hv_ratio"].append(round(iv_hv_ratio, 2) if pd.notna(iv_hv_ratio) else np.nan)
        cbas_cols["cbas_leverage"].append(round(leverage, 2) if pd.notna(leverage) else np.nan)
        cbas_cols["cbas_breakeven_pct"].append(round(breakeven_pct, 2) if pd.notna(breakeven_pct) else np.nan)

    for k, vals in cbas_cols.items():
        df[k] = vals

    # Save enriched cb_all CSV
    df.to_csv(cb_all_path, index=False, encoding="utf-8-sig")

    # Undervalued CBAS Screen (Practical & Realistic):
    # - Clean active CB, T_cbas >= 0.5 yr (enough time for option upside)
    # - Financially credible so brokers actually strip CBAS: fin_score >= 60 & eps_q1q3 > 0 & debt_ratio < 60%
    # - Market CBAS price reasonable (<= 25元 so leverage & downside cap stay attractive; typical CBAS sweet spot 3~22元!)
    # - Undervalued EVEN under conservative volatility (cbas_mkt_price < cbas_theo_cons, discount >= 15%)
    # - Liquid (vol_5d >= 10 lots)
    cbas_screen = df[
        (df["is_clean_active"] == 1)
        & (df["cbas_years"] >= 0.5)
        & (df["fin_score"] >= 60.0)
        & (df["eps_q1q3"] > 0)
        & (df["debt_ratio_pct"] < 60.0)
        & (df["cbas_mkt_price"] <= 28.0)
        & (df["cbas_theo_cons"] >= 4.0)
        & (df["cbas_disc_cons_pct"] >= 10.0)
        & (df["vol_5d"] >= 10)
    ].sort_values(["cbas_disc_cons_pct", "cbas_iv_hv_ratio"], ascending=[False, True]).reset_index(drop=True)

    # Also save broader CBAS undervalued (including CBAS > 28 or lower volume, base theo > mkt)
    cbas_screen_all = df[
        (df["is_clean_active"] == 1)
        & (df["cbas_years"] >= 0.5)
        & (df["fin_score"] >= 55.0)
        & (df["cbas_disc_pct"] >= 15.0)
    ].sort_values(["cbas_disc_cons_pct"], ascending=False).reset_index(drop=True)

    # Screen 4: Near At-The-Money (ATM) Undervalued CB / CBAS (Parity 80 ~ 120, i.e., stock within ±20% of conv_price)
    df["atm_dist_pct"] = (df["parity"] - 100.0).round(2)
    df["is_atm_band"] = ((df["parity"] >= 80.0) & (df["parity"] <= 120.0)).astype(int)
    df.to_csv(cb_all_path, index=False, encoding="utf-8-sig")

    atm_screen = df[
        (df["is_clean_active"] == 1)
        & (df["parity"] >= 80.0)
        & (df["parity"] <= 120.0)
        & (df["cbas_years"] >= 0.5)
        & (df["fin_score"] >= 60.0)
        & (df["eps_q1q3"] > 0)
        & (df["debt_ratio_pct"] < 60.0)
        & (df["vol_5d"] >= 10)
        & (df["cbas_disc_cons_pct"] >= 5.0)
    ].sort_values(["cbas_disc_cons_pct", "discount_pct"], ascending=[False, False]).reset_index(drop=True)

    cbas_screen.to_csv(cb_dir / "cb_screen3_cbas_undervalued.csv", index=False, encoding="utf-8-sig")
    cbas_screen_all.to_csv(cb_dir / "cb_screen3_cbas_undervalued_all.csv", index=False, encoding="utf-8-sig")
    atm_screen.to_csv(cb_dir / "cb_screen4_atm_undervalued.csv", index=False, encoding="utf-8-sig")

    # Update SQLite snapshot if db exists
    db_path = base / "taiwan_market.db"
    if db_path.exists():
        conn = sqlite3.connect(str(db_path))
        try:
            df.to_sql(f"cb_snapshot_{as_of_compact}", conn, if_exists="replace", index=False)
            conn.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS "idx_cb_snapshot_pk" ON "cb_snapshot_{as_of_compact}" ("cb_id")')
            conn.commit()
        finally:
            conn.close()

    print(f"=== CBAS Undervalued Screening (as of {as_of_date}) ===")
    print(f"Strict Undervalued CBAS (fin>=60, T>=0.5y, CBAS<=28, cons_disc>=10%, 5d_vol>=10): {len(cbas_screen)} CBs")
    print(f"Broad Undervalued CBAS (fin>=55, base_disc>=15%): {len(cbas_screen_all)} CBs")

    cols = [
        "cb_id", "cb_name", "mkt_price", "cbas_mkt_price", "cbas_theo_cons", "cbas_theo_base",
        "cbas_disc_cons_pct", "cbas_iv_pct", "vol_used_pct", "cbas_iv_hv_ratio",
        "cbas_leverage", "cbas_breakeven_pct", "cbas_years", "in_lockup", "vol_5d", "ocf_ytd_m", "fin_score",
    ]
    print("\n=== Top 25 Undervalued CBAS (Sorted by Conservative Discount %) ===")
    print(cbas_screen[cols].head(25).to_string(index=False))

    # Also highlight OCF > 0 & Not in lockup & CBAS <= 20 (ultra-clean immediately actionable!)
    clean_now = cbas_screen[
        (cbas_screen["cbas_mkt_price"] <= 20.0)
        & (cbas_screen["in_lockup"] == 0)
        & ((cbas_screen["ocf_ytd_m"].isna()) | (cbas_screen["ocf_ytd_m"] > 0))
    ]
    print(f"\n=== Ultra-Clean Actionable CBAS (已過閉鎖期 + CBAS<=20元 + 無負OCF): {len(clean_now)} CBs ===")
    print(clean_now[cols].head(15).to_string(index=False))

    atm_cols = [
        "cb_id", "cb_name", "mkt_price", "parity", "conv_premium_pct",
        "cbas_mkt_price", "cbas_theo_cons", "cbas_disc_cons_pct",
        "cbas_iv_pct", "vol_used_pct", "cbas_leverage", "cbas_breakeven_pct",
        "cbas_years", "in_lockup", "vol_5d", "ocf_ytd_m", "fin_score",
    ]
    print(f"\n=== Screen 4: Near-ATM (Parity 80~120) Undervalued CB/CBAS: {len(atm_screen)} CBs ===")
    print(atm_screen[atm_cols].to_string(index=False))


if __name__ == "__main__":
    run_cbas_analysis(Path(__file__).resolve().parent)
