#!/usr/bin/env python3
"""Derive Taiwan futures & options settlement dates from local taiwan_market.db.

Outputs:
1. settlement_calendar.csv & SQLite table `settlement_calendar`
   - Covers every single-leg monthly (`YYYYMM`), Wednesday weekly (`YYYYMMWn`),
     and Friday weekly (`YYYYMMFn`) contract across futures & options.
2. trading_day_settlement.csv & SQLite table `trading_day_settlement`
   - Daily trading calendar enriched with front-month contract, settlement flags,
     calendar days and trading days remaining until monthly settlement.
3. SQLite view `v_futures_daily_with_settlement`
   - Convenience view joining `futures_daily` with contract settlement info.
"""

from __future__ import annotations

import argparse
import datetime as dt
import re
import sqlite3
from pathlib import Path

import pandas as pd

RE_MONTHLY = re.compile(r"^(\d{4})(\d{2})$")
RE_WEEKLY_WED = re.compile(r"^(\d{4})(\d{2})W(\d)$")
RE_WEEKLY_FRI = re.compile(r"^(\d{4})(\d{2})F(\d)$")


def nth_weekday(year: int, month: int, weekday: int, n: int) -> str:
    """Return ISO date for the n-th weekday (Mon=0..Sun=6) of given year/month."""
    first = dt.date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    day = first + dt.timedelta(days=offset + 7 * (n - 1))
    return day.isoformat()


def classify_and_schedule(contract_date: str) -> tuple[str, str | None]:
    m = RE_MONTHLY.match(contract_date)
    if m:
        y, mo = int(m.group(1)), int(m.group(2))
        return "monthly", nth_weekday(y, mo, weekday=2, n=3)  # 3rd Wednesday

    m = RE_WEEKLY_WED.match(contract_date)
    if m:
        y, mo, n = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return "weekly_wed", nth_weekday(y, mo, weekday=2, n=n)  # n-th Wednesday

    m = RE_WEEKLY_FRI.match(contract_date)
    if m:
        y, mo, n = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return "weekly_fri", nth_weekday(y, mo, weekday=4, n=n)  # n-th Friday

    return "other", None


def build_settlement_tables(db_path: Path, out_dir: Path) -> tuple[pd.DataFrame, pd.DataFrame]:
    conn = sqlite3.connect(str(db_path))
    try:
        db_max_date = conn.execute(
            "SELECT MAX(date) FROM futures_daily WHERE trading_session = 'position'"
        ).fetchone()[0]

        # 1. Aggregate single-leg contracts from futures_daily and option_daily (day session)
        df_fut = pd.read_sql_query(
            """
            SELECT contract_date,
                   futures_id AS product_id,
                   MIN(date) AS first_trade_date,
                   MAX(date) AS last_observed_date,
                   SUM(CASE WHEN date = ? AND settlement_price > 0 THEN 1 ELSE 0 END) AS active_on_max_date
            FROM futures_daily
            WHERE trading_session = 'position'
              AND contract_date NOT LIKE '%/%'
            GROUP BY contract_date, futures_id
            """,
            conn,
            params=(db_max_date,),
        )

        df_opt = pd.read_sql_query(
            """
            SELECT contract_date,
                   option_id AS product_id,
                   MIN(date) AS first_trade_date,
                   MAX(date) AS last_observed_date,
                   SUM(CASE WHEN date = ? AND settlement_price > 0 THEN 1 ELSE 0 END) AS active_on_max_date
            FROM option_daily
            WHERE trading_session = 'position'
              AND contract_date NOT LIKE '%/%'
            GROUP BY contract_date, option_id
            """,
            conn,
            params=(db_max_date,),
        )

        combined = pd.concat([df_fut, df_opt], ignore_index=True)

        rows = []
        for contract_date, grp in combined.groupby("contract_date", sort=True):
            ctype, scheduled = classify_and_schedule(contract_date)
            first_d = grp["first_trade_date"].min()
            last_d = grp["last_observed_date"].max()
            active_on_max = int(grp["active_on_max_date"].sum())
            products = ",".join(sorted(grp["product_id"].unique()))

            # A contract is settled if its last observed date is strictly before db_max_date,
            # OR if it was last observed on db_max_date with settlement_price == 0 across all rows.
            is_settled = 1 if (last_d < db_max_date or active_on_max == 0) else 0
            if is_settled:
                settlement_date = last_d
                source = "actual"
            else:
                settlement_date = scheduled or last_d
                source = "scheduled_rule"

            is_postponed = (
                1
                if (is_settled and scheduled is not None and settlement_date != scheduled)
                else 0
            )
            rows.append(
                {
                    "contract_date": contract_date,
                    "contract_type": ctype,
                    "first_trade_date": first_d,
                    "last_observed_date": last_d,
                    "settlement_date": settlement_date,
                    "scheduled_date": scheduled,
                    "is_settled": is_settled,
                    "is_postponed": is_postponed,
                    "source": source,
                    "products": products,
                }
            )

        cal_df = pd.DataFrame(rows).sort_values(
            ["settlement_date", "contract_type", "contract_date"]
        ).reset_index(drop=True)

        # 2. Build daily trading calendar with settlement flags & days-to-settlement
        trading_dates = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT date FROM index_daily_price ORDER BY date"
            ).fetchall()
        ]
        date_to_idx = {d: i for i, d in enumerate(trading_dates)}

        monthly_df = cal_df[cal_df["contract_type"] == "monthly"].sort_values("settlement_date")
        monthly_list = list(
            zip(monthly_df["contract_date"], monthly_df["settlement_date"], monthly_df["is_settled"])
        )
        monthly_settle_set = set(monthly_df["settlement_date"])
        wed_settle_set = set(cal_df[cal_df["contract_type"] == "weekly_wed"]["settlement_date"])
        fri_settle_set = set(cal_df[cal_df["contract_type"] == "weekly_fri"]["settlement_date"])

        daily_rows = []
        m_ptr = 0
        for idx, d in enumerate(trading_dates):
            while m_ptr < len(monthly_list) and monthly_list[m_ptr][1] < d:
                m_ptr += 1
            if m_ptr < len(monthly_list):
                fm_contract, fm_settle, fm_is_settled = monthly_list[m_ptr]
                cal_days = (dt.date.fromisoformat(fm_settle) - dt.date.fromisoformat(d)).days
                if fm_settle in date_to_idx:
                    td_days: int | None = date_to_idx[fm_settle] - idx
                else:
                    # For unexpired front month (e.g. 202612), estimate remaining weekdays
                    d_cur = dt.date.fromisoformat(d)
                    d_end = dt.date.fromisoformat(fm_settle)
                    td_days = sum(
                        1
                        for k in range(1, (d_end - d_cur).days + 1)
                        if (d_cur + dt.timedelta(days=k)).weekday() < 5
                    )
            else:
                fm_contract = fm_settle = None
                cal_days = td_days = None

            daily_rows.append(
                {
                    "date": d,
                    "front_month_contract": fm_contract,
                    "front_month_settlement_date": fm_settle,
                    "is_monthly_settlement_day": 1 if d in monthly_settle_set else 0,
                    "is_weekly_wed_settlement_day": 1 if d in wed_settle_set else 0,
                    "is_weekly_fri_settlement_day": 1 if d in fri_settle_set else 0,
                    "calendar_days_to_monthly_settlement": cal_days,
                    "trading_days_to_monthly_settlement": td_days,
                }
            )

        daily_df = pd.DataFrame(daily_rows)

        # 3. Write CSVs
        out_dir.mkdir(parents=True, exist_ok=True)
        cal_df.to_csv(out_dir / "settlement_calendar.csv", index=False)
        daily_df.to_csv(out_dir / "trading_day_settlement.csv", index=False)

        # 4. Write SQLite tables & convenience view
        cal_df.to_sql("settlement_calendar", conn, if_exists="replace", index=False)
        conn.execute(
            'CREATE UNIQUE INDEX IF NOT EXISTS "idx_settlement_calendar_pk" ON "settlement_calendar" ("contract_date")'
        )
        conn.execute(
            'CREATE INDEX IF NOT EXISTS "idx_settlement_calendar_date" ON "settlement_calendar" ("settlement_date", "contract_type")'
        )

        daily_df.to_sql("trading_day_settlement", conn, if_exists="replace", index=False)
        conn.execute(
            'CREATE UNIQUE INDEX IF NOT EXISTS "idx_trading_day_settlement_pk" ON "trading_day_settlement" ("date")'
        )

        conn.execute('DROP VIEW IF EXISTS "v_futures_daily_with_settlement"')
        conn.execute(
            """
            CREATE VIEW "v_futures_daily_with_settlement" AS
            SELECT f.*,
                   s.contract_type,
                   s.settlement_date,
                   s.is_settled,
                   CASE WHEN f.date = s.settlement_date THEN 1 ELSE 0 END AS is_contract_settlement_day,
                   CAST(julianday(s.settlement_date) - julianday(f.date) AS INTEGER) AS calendar_days_to_settlement
            FROM futures_daily f
            LEFT JOIN settlement_calendar s
              ON f.contract_date = s.contract_date
            """
        )
        conn.commit()
        return cal_df, daily_df
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description="Build Taiwan futures & options settlement calendar from SQLite DB")
    parser.add_argument("--db", default="taiwan_market.db")
    parser.add_argument("--out-dir", default=".")
    args = parser.parse_args()

    base = Path(__file__).resolve().parent
    db_path = (base / args.db).resolve()
    out_dir = (base / args.out_dir).resolve()

    cal_df, daily_df = build_settlement_tables(db_path, out_dir)
    print(f"settlement_calendar: {len(cal_df):,} contracts written")
    print(cal_df.groupby(["contract_type", "is_settled"]).size().to_string())
    print(f"\nPostponed / holiday-adjusted settlements ({int(cal_df['is_postponed'].sum())} total):")
    print(
        cal_df[cal_df["is_postponed"] == 1][
            ["contract_date", "contract_type", "scheduled_date", "settlement_date", "products"]
        ].to_string(index=False)
    )
    print(f"\ntrading_day_settlement: {len(daily_df):,} trading days written")
    print("Sample latest 10 trading days:")
    print(daily_df.tail(10).to_string(index=False))


if __name__ == "__main__":
    main()
