#!/usr/bin/env python3
"""Export Taiwan CB screening results (as of 2026-12-04) into:
1. Styled multi-sheet Excel workbook: cb/CB_Screening_Report_20261204.xlsx
2. Publication-quality A4 landscape PDF: cb/CB_Screening_Report_20261204.pdf
"""

from __future__ import annotations

import html
import subprocess
from pathlib import Path

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
import pandas as pd

AS_OF_DATE = "2026-12-04"
CHROME_BIN = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

# Column Chinese labels & number formats for Excel
COL_META = {
    "cb_id": ("債券代號", "@", 10),
    "cb_name": ("債券名稱", "@", 14),
    "stock_id": ("標的代號", "@", 10),
    "market": ("市場", "@", 8),
    "industry": ("產業別", "@", 14),
    "mkt_price": ("市價", "0.00", 9),
    "price_source": ("價格來源", "@", 11),
    "vol_today": ("當日量(張)", "#,##0", 11),
    "vol_5d": ("5日量(張)", "#,##0", 11),
    "stock_price": ("標的股價", "0.00", 10),
    "conv_price": ("轉換價", "0.00", 10),
    "parity": ("轉換價值", "0.00", 10),
    "conv_premium_pct": ("轉換溢價%", "0.00", 11),
    "theo_price": ("理論價(基準)", "0.00", 12),
    "theo_price_strict": ("理論價(保守)", "0.00", 12),
    "bond_floor": ("純債底", "0.00", 9),
    "discount_pts": ("折價點數", "0.00", 10),
    "discount_pct": ("折價幅度%", "0.00", 11),
    "discount_strict_pct": ("保守折價%", "0.00", 11),
    "vol_used_pct": ("採用波動率%", "0.00", 12),
    "hv_250d_pct": ("250日波動率%", "0.00", 13),
    "conv_start_date": ("轉換起日", "@", 12),
    "in_lockup": ("閉鎖期", "0", 8),
    "maturity_date": ("到期日", "@", 12),
    "years_to_mat": ("剩餘年期", "0.00", 10),
    "put_end_date": ("賣回迄日", "@", 12),
    "put_price": ("賣回價", "0.00", 9),
    "years_to_put": ("距賣回年", "0.00", 10),
    "ytm_pct": ("到期殖利率%", "0.00", 12),
    "ytp_pct": ("賣回殖利率%", "0.00", 12),
    "rem_bal_m": ("流通餘額(百萬)", "#,##0.0", 14),
    "rem_bal_pct": ("餘額比例%", "0.0", 11),
    "fin_period": ("財報期別", "@", 10),
    "eps_q1q3": ("Q1-Q3 EPS", "0.00", 11),
    "op_margin_pct": ("營益率%", "0.00", 10),
    "net_margin_pct": ("淨利率%", "0.00", 10),
    "roe_ann_pct": ("年化ROE%", "0.00", 11),
    "debt_ratio_pct": ("負債比%", "0.00", 10),
    "current_ratio_pct": ("流動比%", "0.0", 10),
    "equity_to_cb_bal": ("淨值/CB倍數", "0.00", 12),
    "ocf_ytd_m": ("Q1-Q3營業現金流(百萬)", "#,##0.0", 18),
    "ocf_q3_m": ("Q3單季OCF(百萬)", "#,##0.0", 16),
    "fcf_ytd_m": ("Q1-Q3自由現金流(百萬)", "#,##0.0", 18),
    "cash_end_m": ("期末現金(百萬)", "#,##0.0", 14),
    "cash_to_cb_bal": ("現金/CB倍數", "0.00", 12),
    "ocf_to_ni_ratio": ("OCF/淨利比", "0.00", 11),
    "rev_oct_yoy_pct": ("10月營收YoY%", "0.00", 13),
    "rev_ytd_yoy_pct": ("累計營收YoY%", "0.00", 13),
    "fin_score": ("財務評分", "0.0", 10),
}

SCREEN_COLS = [
    "cb_id", "cb_name", "stock_id", "industry", "mkt_price", "theo_price",
    "theo_price_strict", "bond_floor", "discount_pct", "parity", "conv_premium_pct",
    "ytm_pct", "years_to_mat", "conv_start_date", "in_lockup", "vol_5d",
    "eps_q1q3", "op_margin_pct", "roe_ann_pct", "debt_ratio_pct", "current_ratio_pct",
    "equity_to_cb_bal", "ocf_ytd_m", "fcf_ytd_m", "cash_to_cb_bal", "rev_ytd_yoy_pct",
    "fin_score", "rem_bal_m", "vol_used_pct", "maturity_date",
]


def build_excel(
    out_xlsx: Path,
    all_df: pd.DataFrame,
    s1: pd.DataFrame,
    s2: pd.DataFrame,
    s_both: pd.DataFrame,
    dropped_ocf: pd.DataFrame,
) -> None:
    wb = openpyxl.Workbook()

    # Common styles
    font_title = Font(name="PingFang TC", size=16, bold=True, color="FFFFFF")
    font_subtitle = Font(name="PingFang TC", size=10, color="D9E1F2")
    font_sec = Font(name="PingFang TC", size=12, bold=True, color="1F3864")
    font_hdr = Font(name="PingFang TC", size=10, bold=True, color="FFFFFF")
    font_body = Font(name="PingFang TC", size=10, color="1F2937")
    font_bold = Font(name="PingFang TC", size=10, bold=True, color="1F2937")
    font_green = Font(name="PingFang TC", size=10, bold=True, color="0F5132")
    font_red = Font(name="PingFang TC", size=10, bold=True, color="842029")

    fill_navy = PatternFill("solid", fgColor="1F3864")
    fill_subhdr = PatternFill("solid", fgColor="2F5597")
    fill_zebra = PatternFill("solid", fgColor="F5F8FC")
    fill_sec = PatternFill("solid", fgColor="E8EEF7")
    fill_green = PatternFill("solid", fgColor="D1E7DD")
    fill_amber = PatternFill("solid", fgColor="FFF3CD")
    fill_red = PatternFill("solid", fgColor="F8D7DA")

    thin_side = Side(style="thin", color="D1D5DB")
    border_cell = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    # --- Sheet 1: 摘要與模型說明 ---
    ws0 = wb.active
    ws0.title = "摘要與模型說明"
    ws0.views.sheetView[0].showGridLines = True

    ws0.merge_cells("A1:G1")
    ws0["A1"] = f"台股可轉債（CB）理論價折價與財務健檢篩選報表（資料日：{AS_OF_DATE}）"
    ws0["A1"].font = font_title
    ws0["A1"].fill = fill_navy
    ws0["A1"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws0.row_dimensions[1].height = 34

    ws0.merge_cells("A2:G2")
    ws0["A2"] = "資料來源：櫃買中心 TPEx (RSdrs001 / RSta0113)、TWSE/TPEx OpenAPI (2026 Q3 財報與 10 月營收)、FinMind (2026 Q1–Q3 現金流量表)、標的股 250 日歷史波動率"
    ws0["A2"].font = font_subtitle
    ws0["A2"].fill = fill_subhdr
    ws0["A2"].alignment = Alignment(horizontal="left", vertical="center", indent=1)
    ws0.row_dimensions[2].height = 22

    summary_blocks = [
        ("一、篩選統計總覽", [
            ("全市場流通 CB 總數", f"{len(all_df)} 檔", "TPEx 2026-12-04 完整清單"),
            ("有效篩選母體（排除下櫃／贖回／交換債／餘額<5千萬／剩餘<3月）", f"{int((all_df['is_clean_active']==1).sum())} 檔", "可正常評估與交易之標的"),
            ("篩選 1：市價低於理論價（折價 ≥ 2%）", f"{len(s1)} 檔", f"其中 {int((s1['vol_5d']>=10).sum())} 檔近 5 日量 ≥ 10 張"),
            ("篩選 2：市價 < 100 ＋ 財務良好 ＋ 營業現金流 > 0", f"{len(s2)} 檔", f"原 37 檔中已剔除 {len(dropped_ocf)} 檔營業現金流為負標的"),
            ("雙重交集黃金清單（同時符合篩選 1 & 2 且近 5 日量 ≥ 10 張）", f"{len(s_both)} 檔", "兼顧價格折價、債底保護、現金流與流動性"),
        ]),
        ("二、CB 理論價計算模型（Tsiveriotis-Fernandes CRR 100 步二項樹）", [
            ("定價架構", "債權＋轉換權＋賣回權分拆折現", "股權部分以無風險利率折現，債權部分以含信用利差利率折現"),
            ("無風險利率 (rf)", "1.50%", "台灣公債殖利率基準"),
            ("信用利差 (cs)", "基準 2.00%（總折現率 3.50%）", "同步計算保守版 cs = 3.00%（總折現率 4.50%）"),
            ("波動率 (σ)", "標的股 250 日年化歷史波動率", "限縮於 15%～70%，避免極端飆股灌水理論價"),
            ("特殊條款處理", "完整納入轉換起日（閉鎖期）與賣回權", "閉鎖期內不可提前轉換；若賣回價 > 續抱價值則執行賣回"),
        ]),
        ("三、篩選二「財務狀況良好」量化門檻（2026 Q3 正式財報）", [
            ("獲利能力", "Q1–Q3 累計 EPS > 0 且本業營益率 ≥ 3%", "確認本業獲利，非單靠業外撐場"),
            ("現金流品質（新增）", "2026 Q1–Q3 累計營業現金流 (OCF) > 0", "剔除帳面獲利但現金流出的標的，並附上自由現金流與現金/CB覆蓋倍數"),
            ("償債與資本安全", "負債比 < 55%、流動比 ≥ 150%、保留盈餘 > 0", "低財務槓桿、短期流動性充裕、無累積虧損"),
            ("CB 償還保障", "公司淨值 ≥ CB 流通餘額 3.0 倍", "確保公司資產規模足以覆蓋未轉換 CB 本金"),
        ]),
    ]

    r = 4
    for sec_title, items in summary_blocks:
        ws0.merge_cells(start_row=r, start_column=1, end_row=r, end_column=7)
        ws0.cell(r, 1, sec_title).font = font_sec
        ws0.cell(r, 1).fill = fill_sec
        ws0.row_dimensions[r].height = 24
        r += 1
        for k, v, note in items:
            ws0.merge_cells(start_row=r, start_column=1, end_row=r, end_column=2)
            ws0.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
            ws0.merge_cells(start_row=r, start_column=5, end_row=r, end_column=7)
            c1, c3, c5 = ws0.cell(r, 1, k), ws0.cell(r, 3, v), ws0.cell(r, 5, note)
            c1.font = font_bold
            c3.font = font_green if "檔" in v else font_body
            c5.font = font_body
            for col_i in range(1, 8):
                cell = ws0.cell(r, col_i)
                cell.border = border_cell
                cell.alignment = Alignment(vertical="center", wrap_text=True)
            ws0.row_dimensions[r].height = 21
            r += 1
        r += 1

    for col_i, w in enumerate([22, 22, 16, 16, 20, 20, 20], 1):
        ws0.column_dimensions[get_column_letter(col_i)].width = w

    # --- Helper to write styled data sheet ---
    def write_data_sheet(title: str, df_in: pd.DataFrame, cols: list[str]) -> None:
        ws = wb.create_sheet(title=title)
        use_cols = [c for c in cols if c in df_in.columns]
        ws.freeze_panes = "C2"

        # Header row
        ws.row_dimensions[1].height = 28
        for ci, c in enumerate(use_cols, 1):
            label, _, width = COL_META.get(c, (c, "@", 12))
            cell = ws.cell(1, ci, label)
            cell.font = font_hdr
            cell.fill = fill_navy
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            cell.border = border_cell
            ws.column_dimensions[get_column_letter(ci)].width = width

        # Data rows
        for ri, (_, row) in enumerate(df_in.iterrows(), 2):
            ws.row_dimensions[ri].height = 20
            is_even = ri % 2 == 0
            for ci, c in enumerate(use_cols, 1):
                val = row[c]
                if pd.isna(val):
                    val = None
                _, num_fmt, _ = COL_META.get(c, (c, "@", 12))
                cell = ws.cell(ri, ci, val)
                cell.font = font_body
                cell.border = border_cell
                if is_even:
                    cell.fill = fill_zebra
                if num_fmt == "@":
                    cell.alignment = Alignment(horizontal="left" if c in ("cb_name", "industry") else "center", vertical="center")
                else:
                    cell.number_format = num_fmt
                    cell.alignment = Alignment(horizontal="right", vertical="center")

                # Highlights
                if c == "discount_pct" and val is not None and val >= 10:
                    cell.fill = fill_green
                    cell.font = font_green
                elif c == "ytm_pct" and val is not None and val >= 4.0:
                    cell.fill = fill_green
                    cell.font = font_green
                elif c == "ocf_ytd_m" and val is not None:
                    if val > 0:
                        cell.font = font_green
                    else:
                        cell.fill = fill_red
                        cell.font = font_red
                elif c == "fin_score" and val is not None:
                    if val >= 80:
                        cell.fill = fill_green
                        cell.font = font_green
                    elif val < 40:
                        cell.fill = fill_red
                        cell.font = font_red
                elif c == "in_lockup" and val == 1:
                    cell.fill = fill_amber

        ws.auto_filter.ref = f"A1:{get_column_letter(len(use_cols))}{len(df_in) + 1}"

    write_data_sheet("雙重交集精選_16檔", s_both, SCREEN_COLS)
    write_data_sheet("市價低於100_財務良好_28檔", s2, SCREEN_COLS)
    write_data_sheet("市價低於理論價_200檔", s1, SCREEN_COLS)
    write_data_sheet("OCF為負剔除清單_9檔", dropped_ocf, SCREEN_COLS)
    write_data_sheet("全市場CB明細_387檔", all_df, list(COL_META.keys()))

    wb.save(out_xlsx)
    print(f"Excel saved: {out_xlsx} ({out_xlsx.stat().st_size / 1024:.1f} KB)")


def fmt_num(v, fmt: str = ".2f", suffix: str = "", plus: bool = False) -> str:
    if pd.isna(v):
        return "-"
    s = f"{float(v):+{fmt}}" if plus else f"{float(v):{fmt}}"
    return s + suffix


def build_pdf(
    out_pdf: Path,
    all_df: pd.DataFrame,
    s1: pd.DataFrame,
    s2: pd.DataFrame,
    s_both: pd.DataFrame,
    dropped_ocf: pd.DataFrame,
    render_chrome: bool = True,
) -> None:
    s1_top = s1[(s1["fin_score"] >= 65) & (s1["vol_5d"] >= 20)].head(15).copy()

    def make_golden_rows(df_in: pd.DataFrame) -> str:
        trs = []
        for _, r in df_in.iterrows():
            lock_tag = '<span class="badge warn">閉鎖</span>' if int(r.get("in_lockup", 0)) == 1 else ""
            ytm_cls = "good" if pd.notna(r["ytm_pct"]) and r["ytm_pct"] >= 4.0 else ""
            disc_cls = "good" if pd.notna(r["discount_pct"]) and r["discount_pct"] >= 10.0 else ""
            trs.append(
                f"<tr>"
                f"<td class='c mono'>{html.escape(str(r['cb_id']))}</td>"
                f"<td class='l b'>{html.escape(str(r['cb_name']))} {lock_tag}</td>"
                f"<td class='l sm'>{html.escape(str(r['industry'] or ''))}</td>"
                f"<td class='r b'>{fmt_num(r['mkt_price'])}</td>"
                f"<td class='r'>{fmt_num(r['theo_price'])}</td>"
                f"<td class='r {disc_cls}'>{fmt_num(r['discount_pct'], '.1f', '%')}</td>"
                f"<td class='r {ytm_cls}'>{fmt_num(r['ytm_pct'], '.2f', '%')}</td>"
                f"<td class='r'>{fmt_num(r['years_to_mat'], '.2f')}</td>"
                f"<td class='r'>{fmt_num(r['eps_q1q3'], '.2f')}</td>"
                f"<td class='r'>{fmt_num(r['op_margin_pct'], '.1f', '%')}</td>"
                f"<td class='r'>{fmt_num(r['debt_ratio_pct'], '.1f', '%')}</td>"
                f"<td class='r good'>{fmt_num(r['ocf_ytd_m'], ',.1f', '', True)}</td>"
                f"<td class='r'>{fmt_num(r['fcf_ytd_m'], ',.1f', '', True)}</td>"
                f"<td class='r'>{fmt_num(r['cash_to_cb_bal'], '.2f', 'x')}</td>"
                f"<td class='r'>{fmt_num(r['vol_5d'], ',.0f')}</td>"
                f"<td class='c b'>{fmt_num(r['fin_score'], '.0f')}</td>"
                f"</tr>"
            )
        return "\n".join(trs)

    def make_s1_rows(df_in: pd.DataFrame) -> str:
        trs = []
        for _, r in df_in.iterrows():
            lock_tag = '<span class="badge warn">閉鎖</span>' if int(r.get("in_lockup", 0)) == 1 else '<span class="badge ok">可轉</span>'
            ocf_str = fmt_num(r["ocf_ytd_m"], ",.1f", "", True) if pd.notna(r.get("ocf_ytd_m")) else "-"
            ocf_cls = "good" if pd.notna(r.get("ocf_ytd_m")) and r["ocf_ytd_m"] > 0 else ("bad" if pd.notna(r.get("ocf_ytd_m")) and r["ocf_ytd_m"] < 0 else "")
            trs.append(
                f"<tr>"
                f"<td class='c mono'>{html.escape(str(r['cb_id']))}</td>"
                f"<td class='l b'>{html.escape(str(r['cb_name']))}</td>"
                f"<td class='c'>{lock_tag}</td>"
                f"<td class='r b'>{fmt_num(r['mkt_price'])}</td>"
                f"<td class='r'>{fmt_num(r['theo_price'])}</td>"
                f"<td class='r'>{fmt_num(r['theo_price_strict'])}</td>"
                f"<td class='r good'>{fmt_num(r['discount_pct'], '.1f', '%')}</td>"
                f"<td class='r'>{fmt_num(r['parity'])}</td>"
                f"<td class='r'>{fmt_num(r['conv_premium_pct'], '.1f', '%')}</td>"
                f"<td class='r'>{fmt_num(r['ytm_pct'], '.2f', '%')}</td>"
                f"<td class='r'>{fmt_num(r['years_to_mat'], '.2f')}</td>"
                f"<td class='r'>{fmt_num(r['vol_used_pct'], '.0f', '%')}</td>"
                f"<td class='r {ocf_cls}'>{ocf_str}</td>"
                f"<td class='r'>{fmt_num(r['vol_5d'], ',.0f')}</td>"
                f"<td class='c b'>{fmt_num(r['fin_score'], '.0f')}</td>"
                f"</tr>"
            )
        return "\n".join(trs)

    def make_dropped_rows(df_in: pd.DataFrame) -> str:
        trs = []
        for _, r in df_in.iterrows():
            trs.append(
                f"<tr>"
                f"<td class='c mono'>{html.escape(str(r['cb_id']))}</td>"
                f"<td class='l b'>{html.escape(str(r['cb_name']))}</td>"
                f"<td class='l sm'>{html.escape(str(r['industry'] or ''))}</td>"
                f"<td class='r'>{fmt_num(r['mkt_price'])}</td>"
                f"<td class='r'>{fmt_num(r['eps_q1q3'], '.2f')}</td>"
                f"<td class='r'>{fmt_num(r['op_margin_pct'], '.1f', '%')}</td>"
                f"<td class='r'>{fmt_num(r['debt_ratio_pct'], '.1f', '%')}</td>"
                f"<td class='r bad'>{fmt_num(r['ocf_ytd_m'], ',.1f', '', True)}</td>"
                f"<td class='r'>{fmt_num(r['cash_to_cb_bal'], '.2f', 'x')}</td>"
                f"<td class='r'>{fmt_num(r['vol_5d'], ',.0f')}</td>"
                f"<td class='c'>{fmt_num(r['fin_score'], '.0f')}</td>"
                f"</tr>"
            )
        return "\n".join(trs)

    html_doc = f"""<!DOCTYPE html>
<html lang="zh-Hant">
<head>
<meta charset="utf-8" />
<title>台股可轉債篩選分析報告 ({AS_OF_DATE})</title>
<style>
  @page {{
    size: A4 landscape;
    margin: 9mm 10mm 9mm 10mm;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    font-family: "PingFang TC", "STHeiti", "Hiragino Sans GB", "Microsoft JhengHei", sans-serif;
    color: #1f2937;
    font-size: 9.2pt;
    line-height: 1.42;
    margin: 0;
  }}
  .header {{
    background: linear-gradient(135deg, #162c52 0%, #264a84 100%);
    color: #ffffff;
    padding: 14px 18px;
    border-radius: 8px;
    margin-bottom: 12px;
  }}
  .header h1 {{
    font-size: 16pt;
    margin: 0 0 4px 0;
    letter-spacing: 0.5px;
  }}
  .header .sub {{
    font-size: 8.6pt;
    color: #dbeafe;
    margin: 0;
  }}
  .kpi-grid {{
    display: grid;
    grid-template-columns: repeat(4, 1fr);
    gap: 10px;
    margin-bottom: 12px;
  }}
  .kpi {{
    background: #f8fafc;
    border: 1px solid #cbd5e1;
    border-left: 4px solid #1f3864;
    border-radius: 6px;
    padding: 9px 12px;
  }}
  .kpi.accent {{ border-left-color: #0f766e; }}
  .kpi .lbl {{ font-size: 8pt; color: #475569; margin-bottom: 2px; }}
  .kpi .val {{ font-size: 15pt; font-weight: 700; color: #0f172a; }}
  .kpi .note {{ font-size: 7.5pt; color: #64748b; margin-top: 2px; }}
  .box-row {{
    display: grid;
    grid-template-columns: 1.15fr 0.85fr;
    gap: 12px;
    margin-bottom: 10px;
  }}
  .box {{
    background: #ffffff;
    border: 1px solid #dbe2ea;
    border-radius: 6px;
    padding: 10px 13px;
  }}
  .box h3 {{
    font-size: 10.2pt;
    color: #1f3864;
    margin: 0 0 6px 0;
    border-bottom: 1.5px solid #e2e8f0;
    padding-bottom: 4px;
  }}
  .box ul {{
    margin: 0;
    padding-left: 16px;
    font-size: 8.6pt;
  }}
  .box li {{ margin-bottom: 3px; }}
  .example {{
    background: #f0fdf4;
    border: 1px solid #bbf7d0;
    border-radius: 6px;
    padding: 8px 12px;
    font-size: 8.5pt;
    margin-top: 6px;
  }}
  h2 {{
    font-size: 11pt;
    color: #162c52;
    margin: 7px 0 4px 0;
    padding-left: 8px;
    border-left: 4px solid #264a84;
  }}
  .desc {{
    font-size: 8.3pt;
    color: #475569;
    margin: 0 0 6px 0;
  }}
  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 7.8pt;
    margin-bottom: 6px;
  }}
  thead th {{
    background: #1f3864;
    color: #ffffff;
    font-weight: 600;
    padding: 4.5px 4px;
    border: 1px solid #1f3864;
    text-align: center;
    white-space: nowrap;
  }}
  tbody td {{
    padding: 3.4px 4px;
    border: 1px solid #e2e8f0;
    white-space: nowrap;
  }}
  table.compact {{
    font-size: 7.5pt;
  }}
  table.compact thead th {{
    padding: 3.5px 3.5px;
  }}
  table.compact tbody td {{
    padding: 2.5px 3.5px;
  }}
  tbody tr:nth-child(even) {{ background: #f8fafc; }}
  .c {{ text-align: center; }}
  .l {{ text-align: left; }}
  .r {{ text-align: right; font-variant-numeric: tabular-nums; }}
  .b {{ font-weight: 700; }}
  .sm {{ font-size: 7.4pt; color: #475569; }}
  .mono {{ font-family: "Menlo", "Monaco", monospace; font-size: 7.8pt; }}
  .good {{ color: #0f5132; font-weight: 700; background: #ecfdf5; }}
  .bad {{ color: #991b1b; font-weight: 700; background: #fef2f2; }}
  .badge {{
    display: inline-block;
    font-size: 6.8pt;
    padding: 1px 4px;
    border-radius: 3px;
    font-weight: 600;
    vertical-align: middle;
  }}
  .badge.warn {{ background: #fef3c7; color: #92400e; }}
  .badge.ok {{ background: #dcfce7; color: #166534; }}
  .page-break {{ page-break-before: always; }}
  .warn-note {{
    background: #fffbeb;
    border: 1px solid #fde68a;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 8pt;
    color: #78350f;
    margin-bottom: 5px;
  }}
  .footer {{
    font-size: 7.3pt;
    color: #64748b;
    text-align: right;
    margin-top: 3px;
  }}
</style>
</head>
<body>

<div class="header">
  <h1>台股可轉債（CB）理論價折價與財務健檢篩選報告</h1>
  <p class="sub">資料基準日：{AS_OF_DATE} ｜ 資料來源：櫃買中心 TPEx（RSdrs001 / RSta0113）、TWSE/TPEx 2026 Q3 財報與 10 月營收、FinMind 2026 Q1–Q3 現金流量表</p>
</div>

<div class="kpi-grid">
  <div class="kpi">
    <div class="lbl">全市場有效 CB 母體</div>
    <div class="val">{int((all_df['is_clean_active']==1).sum())} 檔</div>
    <div class="note">自 387 檔中排除下櫃／贖回／交換債／小額</div>
  </div>
  <div class="kpi">
    <div class="lbl">篩選一：市價低於理論價 (≥2%)</div>
    <div class="val">{len(s1)} 檔</div>
    <div class="note">其中 {int((s1['vol_5d']>=10).sum())} 檔近 5 日量 ≥ 10 張</div>
  </div>
  <div class="kpi accent">
    <div class="lbl">篩選二：市價&lt;100＋財務良好＋OCF&gt;0</div>
    <div class="val">{len(s2)} 檔</div>
    <div class="note">已剔除 {len(dropped_ocf)} 檔營業現金流為負標的</div>
  </div>
  <div class="kpi accent">
    <div class="lbl">雙重交集黃金清單（含流動性）</div>
    <div class="val">{len(s_both)} 檔</div>
    <div class="note">市價&lt;100 ＋ 折價≥2% ＋ OCF&gt;0 ＋ 5日量≥10</div>
  </div>
</div>

<div class="box-row">
  <div class="box">
    <h3>一、CB 理論價計算模型（Tsiveriotis-Fernandes CRR 100 步二項樹）</h3>
    <ul>
      <li><b>拆解折現核心</b>：將可轉債節點拆分為「股權部分（預期轉股，以無風險利率 <b>r = 1.50%</b> 折現）」與「債權部分（預期還本或賣回，以含信用利差利率 <b>r + cs = 3.50%</b> 折現）」，同步計算保守版 <b>cs = 3.00%（4.50%）</b> 交叉檢驗。</li>
      <li><b>波動率假設</b>：採標的股真實 250 日年化歷史波動率（<code>hv_250d</code>），並限縮於 <b>15%～70%</b> 避免極端飆股高估買權價值。</li>
      <li><b>條款精準納入</b>：轉換比率 <code>100 / 轉換價</code>、剩餘到期年期、閉鎖期（<code>轉換起日</code>前不可提前轉換）與最近賣回權。</li>
    </ul>
    <div class="example">
      <b>實例拆解 — 68901 來億一KY</b>：股價 139.5、轉換價 237.5、剩餘 1.99 年、波動率 56.0% → 轉換價值 <b>58.74</b>、純債底 <b>93.28</b>、內嵌選擇權 <b>9.66</b> → <b>理論價 102.94</b>（保守 101.37），對照市價 <b>87.75</b> 折價 <b>14.8%</b>，甚至低於純債底。
    </div>
  </div>
  <div class="box">
    <h3>二、「財務狀況良好」篩選門檻（2026 Q3 正式財報）</h3>
    <ul>
      <li><b>價格門檻</b>：最新市價（或近 5 日收盤）<b>&lt; 100.0</b>，且流通餘額 ≥ 5,000 萬、剩餘年期 ≥ 0.25 年。</li>
      <li><b>本業獲利</b>：2026 Q1–Q3 累計 <b>EPS &gt; 0</b>、<b>營業利益率 ≥ 3%</b>、<b>保留盈餘 &gt; 0</b>。</li>
      <li><b>現金流品質（本次新增）</b>：2026 Q1–Q3 累計<b>營業現金流（OCF）&gt; 0</b>，並附上自由現金流（FCF）與帳上現金覆蓋 CB 餘額倍數。</li>
      <li><b>償債結構</b>：<b>負債比 &lt; 55%</b>、<b>流動比率 ≥ 150%</b>、<b>公司淨值 ≥ CB 流通餘額 3 倍</b>。</li>
    </ul>
  </div>
</div>

<div class="box" style="margin-top: 8px;">
  <h3>三、亮點分類速覽（均符合 2026 Q1–Q3 營業現金流為正、近 5 日有量）</h3>
  <ul>
    <li><b>高殖利率防守型（市價低於面額且 YTM ≥ 4.5%）</b>：<b>68901 來億一KY</b>（87.75 元、YTM <b>6.80%</b>、1.99 年、OCF +26.3 億）、<b>83742 羅昇二</b>（94.90 元、YTM <b>5.68%</b>、0.95 年）、<b>67681 志強一KY</b>（95.80 元、YTM <b>4.85%</b>、現金覆蓋 8.25x）、<b>31413 晶宏三</b>（97.90 元、YTM <b>4.75%</b>、0.46 年、現金覆蓋 <b>27.18x</b>）；另篩選二含 <b>45721 駐龍一</b>（96.60 元、YTM 5.80%）。</li>
    <li><b>低於 100 ＋ 高折價進攻彈性型</b>：<b>61012 寬魚國際二</b>（市價 94.00 甚至低於轉換價值 95.12、財務分 93）、<b>24922 華新科二</b>（市價 92.20、折價 14.6%、OCF +44.2 億、5 日量 2,326 張）、<b>69032 巨漢二</b>（市價 97.00、折價 12.8%、EPS 20.92、OCF +12.3 億）、<b>52892 宜鼎二</b>（市價 96.00、OCF +76.3 億、財務分 87）。</li>
  </ul>
</div>

<div class="page-break"></div>

<h2>雙重交集黃金清單（{len(s_both)} 檔：市價 &lt; 100 ＋ 低於理論價 ≥ 2% ＋ 財務良好 ＋ OCF &gt; 0 ＋ 5日量 ≥ 10張）</h2>
<table>
  <thead>
    <tr>
      <th>代號</th><th>名稱</th><th>產業</th><th>市價</th><th>理論價</th><th>折價%</th><th>到期YTM</th><th>年期</th>
      <th>Q1-Q3 EPS</th><th>營益率</th><th>負債比</th><th>營業現金流(M)</th><th>自由現金流(M)</th><th>現金/CB</th><th>5日量</th><th>財務分</th>
    </tr>
  </thead>
  <tbody>
    {make_golden_rows(s_both)}
  </tbody>
</table>
<div class="footer">註：營業現金流／自由現金流為 2026 Q1–Q3 累計金額（單位：百萬台幣）；「閉鎖」代表尚未到達轉換起日。</div>

<div class="page-break"></div>

<h2>篩選二完整清單（共 {len(s2)} 檔：市價 &lt; 100 ＋ 財務狀況良好 ＋ 2026 Q1–Q3 營業現金流 &gt; 0）</h2>
<p class="desc">包含所有符合財務與營業現金流門檻的低於面額標的（含成交量較小或折價 &lt; 2% 者），依綜合財務評分與到期殖利率排序。</p>
<table class="compact">
  <thead>
    <tr>
      <th>代號</th><th>名稱</th><th>產業</th><th>市價</th><th>理論價</th><th>折價%</th><th>到期YTM</th><th>年期</th>
      <th>Q1-Q3 EPS</th><th>營益率</th><th>負債比</th><th>營業現金流(M)</th><th>自由現金流(M)</th><th>現金/CB</th><th>5日量</th><th>財務分</th>
    </tr>
  </thead>
  <tbody>
    {make_golden_rows(s2)}
  </tbody>
</table>

<div class="page-break"></div>

<h2>篩選一精選：市價低於理論價前 15 強（已濾除高信用風險：財務分 ≥ 65 且 5日量 ≥ 20張）</h2>
<div class="warn-note">
  <b>信用風險提醒</b>：若未過濾財報，折價榜首多為虧損或高負債標的（如 68732 泓德能源二市價 57.0、財務分 14），屬於市場定價的違約折價而非安全便宜；另「閉鎖」標的因處於發行後 3 個月內不可轉換期，常見暫時性折價。
</div>
<table class="compact">
  <thead>
    <tr>
      <th>代號</th><th>名稱</th><th>轉換狀態</th><th>市價</th><th>理論價(基準)</th><th>理論價(保守)</th><th>折價%</th>
      <th>轉換價值</th><th>轉換溢價%</th><th>到期YTM</th><th>年期</th><th>波動率σ</th><th>營業現金流(M)</th><th>5日量</th><th>財務分</th>
    </tr>
  </thead>
  <tbody>
    {make_s1_rows(s1_top)}
  </tbody>
</table>

<h2>附錄：因「2026 Q1–Q3 營業現金流為負」自篩選二剔除之標的（共 {len(dropped_ocf)} 檔）</h2>
<p class="desc">下列標的雖帳面 EPS 為正且負債比／流動比達標，但 2026 前三季營業活動現金呈淨流出，加入 OCF &gt; 0 條件後予以剔除：</p>
<table class="compact">
  <thead>
    <tr>
      <th>代號</th><th>名稱</th><th>產業</th><th>市價</th><th>Q1-Q3 EPS</th><th>營益率</th><th>負債比</th><th>Q1-Q3 營業現金流(M)</th><th>現金/CB</th><th>5日量</th><th>財務分</th>
    </tr>
  </thead>
  <tbody>
    {make_dropped_rows(dropped_ocf)}
  </tbody>
</table>
<div class="footer">免責聲明：本報表為量化模型與公開財報之數據整理，不構成投資建議；實際交易前請留意流動性、賣回／贖回公告與最新股價波動。</div>
</body>
</html>
"""

    tmp_html = out_pdf.with_suffix(".html")
    tmp_html.write_text(html_doc, encoding="utf-8")
    if not render_chrome:
        print(f"HTML saved: {tmp_html}")
        return

    cmd = [
        CHROME_BIN,
        "--headless=new",
        "--disable-gpu",
        "--user-data-dir=/tmp/chrome_pdf_profile",
        "--no-pdf-header-footer",
        f"--print-to-pdf={out_pdf}",
        tmp_html.as_uri(),
    ]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    if res.returncode != 0 or not out_pdf.exists():
        raise RuntimeError(f"Chrome PDF failed (rc={res.returncode}): {res.stderr[:500]}")
    tmp_html.unlink(missing_ok=True)
    print(f"PDF saved: {out_pdf} ({out_pdf.stat().st_size / 1024:.1f} KB)")


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--html-only", action="store_true", help="Write Excel & HTML without invoking Chrome")
    args = parser.parse_args()

    base = Path(__file__).resolve().parent
    cb_dir = base / "cb"

    all_df = pd.read_csv(cb_dir / "cb_all_20261204.csv", dtype={"cb_id": str, "stock_id": str})
    s1 = pd.read_csv(cb_dir / "cb_screen1_below_theoretical.csv", dtype={"cb_id": str, "stock_id": str})
    s2 = pd.read_csv(cb_dir / "cb_screen2_below_100_healthy.csv", dtype={"cb_id": str, "stock_id": str})
    s_both = pd.read_csv(cb_dir / "cb_golden_both_screens.csv", dtype={"cb_id": str, "stock_id": str})

    old_s2 = all_df[
        (all_df["is_clean_active"] == 1)
        & (all_df["mkt_price"] < 100.0)
        & (all_df["eps_q1q3"] > 0)
        & (all_df["op_margin_pct"] >= 3.0)
        & (all_df["debt_ratio_pct"] < 55.0)
        & (all_df["current_ratio_pct"] >= 150.0)
        & (all_df["equity_to_cb_bal"] >= 3.0)
        & (all_df["retained_earnings_k"] > 0)
    ]
    dropped_ocf = old_s2[~old_s2["cb_id"].isin(s2["cb_id"])].sort_values("ocf_ytd_m").reset_index(drop=True)

    out_xlsx = cb_dir / "CB_Screening_Report_20261204.xlsx"
    out_pdf = cb_dir / "CB_Screening_Report_20261204.pdf"

    build_excel(out_xlsx, all_df, s1, s2, s_both, dropped_ocf)
    build_pdf(out_pdf, all_df, s1, s2, s_both, dropped_ocf, render_chrome=not args.html_only)


if __name__ == "__main__":
    main()
