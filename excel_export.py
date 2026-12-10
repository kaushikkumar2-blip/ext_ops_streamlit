"""
Styled Excel Workbook Generator for EXT Operations Dashboard.
Replaces ~/Downloads/build_ext_ops_excel.py -> EXT_ops_phin_delivered_pendency_YYYYMMDD.xlsx
"""

from __future__ import annotations

import io
import pandas as pd
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")
TOTAL_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")

HEADER_FONT = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
BODY_FONT = Font(name="Calibri", size=10, color="0F172A")
BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="0F172A")

THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)


def _write_df_to_sheet(
    ws,
    df: pd.DataFrame,
    title: str,
    int_cols: set[str],
    highlight_last_row: bool = False,
) -> None:
    ws.views.sheetView[0].showGridLines = True

    ws.cell(row=1, column=1, value=title).font = Font(name="Calibri", size=13, bold=True, color="0F172A")
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(len(df.columns), 2))

    start_row = 3
    for col_idx, col_name in enumerate(df.columns, start=1):
        cell = ws.cell(row=start_row, column=col_idx, value=col_name)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")
        cell.border = THIN_BORDER

    for row_offset, (_, row) in enumerate(df.iterrows(), start=1):
        r_idx = start_row + row_offset
        is_total_row = highlight_last_row and (row_offset == len(df))
        for col_idx, col_name in enumerate(df.columns, start=1):
            val = row[col_name]
            if pd.isna(val):
                val = ""
            cell = ws.cell(row=r_idx, column=col_idx, value=val)
            cell.border = THIN_BORDER
            if is_total_row:
                cell.fill = TOTAL_FILL
                cell.font = BOLD_FONT
            else:
                if row_offset % 2 == 0:
                    cell.fill = ZEBRA_FILL
                cell.font = BODY_FONT

            if col_name in int_cols and val != "":
                cell.number_format = "#,##0"
                cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

    ws.freeze_panes = f"A{start_row + 1}"

    for col_idx, col_name in enumerate(df.columns, start=1):
        col_letter = get_column_letter(col_idx)
        max_len = max(
            [len(str(col_name))] + [len(f"{v:,}") if isinstance(v, (int, float)) and not pd.isna(v) else len(str(v)) for v in df[col_name]]
        )
        ws.column_dimensions[col_letter].width = max(max_len + 5, 14)


def build_excel_bytes(
    delivered_df: pd.DataFrame,
    pendency_df: pd.DataFrame,
    dod_df: pd.DataFrame,
    metadata: dict,
) -> bytes:
    wb = Workbook()

    # Sheet 1: Summary & Metadata
    ws_meta = wb.active
    ws_meta.title = "Overview"
    ws_meta.cell(row=1, column=1, value="EXT Operations Snapshot Metadata").font = Font(size=14, bold=True)
    meta_rows = [
        ("DATA_BUILD", metadata.get("data_build", "-")),
        ("LAST_REFRESHED", metadata.get("last_refreshed", "-")),
        ("Delivered Through (D-1)", metadata.get("delivered_through", "-")),
        ("PENDENCY_ALL_TOTAL", metadata.get("pendency_all_total", 0)),
        ("DoD Cohort Change", metadata.get("pendency_dod_change", "")),
        ("QaaS Delivered URL", metadata.get("qaas_delivered_url", "-")),
        ("QaaS Pendency URL", metadata.get("qaas_pendency_url", "-")),
        ("NL Override Dates Applied", ", ".join(metadata.get("applied_nl_override_dates", []))),
    ]
    for idx, (k, v) in enumerate(meta_rows, start=3):
        c1 = ws_meta.cell(row=idx, column=1, value=k)
        c2 = ws_meta.cell(row=idx, column=2, value=v)
        c1.font = BOLD_FONT
        c1.fill = SUBHEADER_FILL
        c1.border = THIN_BORDER
        c2.font = BODY_FONT
        c2.border = THIN_BORDER
        if isinstance(v, int):
            c2.number_format = "#,##0"
    ws_meta.column_dimensions["A"].width = 28
    ws_meta.column_dimensions["B"].width = 65

    # Sheet 2: NL Delivered
    nl_df = (
        delivered_df[delivered_df["supply_chain_type"] == "NL"]
        [["reporting_date", "ph_in_count", "forward_delivered_count", "rto_delivered_count"]]
        .sort_values("reporting_date", ascending=False)
        .rename(
            columns={
                "reporting_date": "Date",
                "ph_in_count": "PH-in",
                "forward_delivered_count": "Forward Delivered",
                "rto_delivered_count": "RTO to Seller",
            }
        )
    )
    ws_nl = wb.create_sheet("NL_Delivered_30d")
    _write_df_to_sheet(
        ws_nl,
        nl_df,
        "Non-Large (NL) — Rolling 30d PH-in / Delivered / RTO",
        int_cols={"PH-in", "Forward Delivered", "RTO to Seller"},
    )

    # Sheet 3: Large Delivered
    lg_df = (
        delivered_df[delivered_df["supply_chain_type"] == "Large"]
        [["reporting_date", "ph_in_count", "forward_delivered_count", "rto_delivered_count"]]
        .sort_values("reporting_date", ascending=False)
        .rename(
            columns={
                "reporting_date": "Date",
                "ph_in_count": "PH-in",
                "forward_delivered_count": "Forward Delivered",
                "rto_delivered_count": "RTO to Seller",
            }
        )
    )
    ws_lg = wb.create_sheet("Large_Delivered_30d")
    _write_df_to_sheet(
        ws_lg,
        lg_df,
        "Large — Rolling 30d PH-in / Delivered / RTO",
        int_cols={"PH-in", "Forward Delivered", "RTO to Seller"},
    )

    # Sheet 4: Open Pendency Pivot
    ws_pend = wb.create_sheet("Open_Pendency_Pivot")
    month_cols = {c for c in pendency_df.columns if c != "Final_Status"}
    _write_df_to_sheet(
        ws_pend,
        pendency_df,
        "EXT Open Pendency Pivot (Sep-Dec Intake Cohort)",
        int_cols=month_cols,
        highlight_last_row=True,
    )

    # Sheet 5: DoD History
    ws_dod = wb.create_sheet("Pendency_DoD_History")
    _write_df_to_sheet(
        ws_dod,
        dod_df,
        "Run-over-Run Cohort Total Pendency (DoD Log)",
        int_cols={"total_pendency", "dod_change"},
    )

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
