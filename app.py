"""
EXT Operations Dashboard — Streamlit Application
Replaces ext-ops-live.canvas.tsx & ext-ops-dashboard.canvas.tsx with an automated,
file-backed Streamlit architecture fed by scraper.py (FDP / QaaS BigQuery).
"""

from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import streamlit as st
import yaml

from excel_export import build_excel_bytes

IST = ZoneInfo("Asia/Kolkata")
ROOT_DIR = Path(__file__).resolve().parent
CONFIG_PATH = ROOT_DIR / "config.yaml"


st.set_page_config(
    page_title="EXT Operations Dashboard",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="expanded",
)

@st.cache_data(ttl=30)
def load_config() -> dict:
    if CONFIG_PATH.exists():
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return yaml.safe_load(f)
    return {}


@st.cache_data(ttl=15)
def load_dashboard_data(
    delivered_mtime: float,
    pendency_mtime: float,
    dod_mtime: float,
    meta_mtime: float,
) -> tuple[pd.DataFrame, pd.DataFrame, pd.DataFrame, dict]:
    cfg = load_config()
    deliv_path = ROOT_DIR / cfg.get("jobs", {}).get("delivered", {}).get("output_csv", "data/ext_delivered_last30d.csv")
    pend_path = ROOT_DIR / cfg.get("jobs", {}).get("pendency", {}).get("output_csv", "data/ext_open_pendency_pivot.csv")
    dod_path = ROOT_DIR / cfg.get("paths", {}).get("dod_csv", "data/ext_pendency_dod_daily.csv")
    meta_path = ROOT_DIR / cfg.get("paths", {}).get("metadata_json", "data/metadata.json")

    from delivered_data import ensure_delivered_schema

    delivered_df = pd.read_csv(deliv_path) if deliv_path.exists() else pd.DataFrame()
    if not delivered_df.empty:
        delivered_df = ensure_delivered_schema(delivered_df)

    pendency_df = pd.read_csv(pend_path) if pend_path.exists() else pd.DataFrame()
    dod_df = pd.read_csv(dod_path) if dod_path.exists() else pd.DataFrame()
    metadata = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else {}

    return delivered_df, pendency_df, dod_df, metadata


def _mtime(rel_path: str) -> float:
    p = ROOT_DIR / rel_path
    return p.stat().st_mtime if p.exists() else 0.0


def render_delivered_chain_tab(
    chain_df: pd.DataFrame,
    chain_label: str,
    override_dates: set[str],
) -> None:
    if chain_df.empty:
        st.info(f"No {chain_label} delivered volume rows available.")
        return

    df_sorted = chain_df.sort_values("reporting_date", ascending=True).copy()
    latest_row = df_sorted.iloc[-1]
    last_7d = df_sorted.tail(7)

    c1, c2, c3, c4 = st.columns(4)
    c1.metric(
        f"D-1 PH-in ({latest_row['reporting_date']})",
        f"{int(latest_row['ph_in_count']):,}",
        f"7d avg: {int(last_7d['ph_in_count'].mean()):,}",
    )
    c2.metric(
        f"D-1 Forward Delivered",
        f"{int(latest_row['forward_delivered_count']):,}",
        f"7d avg: {int(last_7d['forward_delivered_count'].mean()):,}",
    )
    c3.metric(
        f"D-1 RTO to Seller",
        f"{int(latest_row['rto_delivered_count']):,}",
        f"7d avg: {int(last_7d['rto_delivered_count'].mean()):,}",
    )
    c4.metric(
        "30-Day Total PH-in / Delivered",
        f"{int(df_sorted['ph_in_count'].sum()):,}",
        f"Fwd Del: {int(df_sorted['forward_delivered_count'].sum()):,}",
    )

    # Formatted Table (most recent date first)
    table_df = (
        df_sorted.sort_values("reporting_date", ascending=False)
        [["reporting_date", "ph_in_count", "forward_delivered_count", "rto_delivered_count"]]
        .copy()
    )
    if chain_label == "NL" and override_dates:
        table_df["source_note"] = table_df["reporting_date"].apply(
            lambda d: "Ops Override (Del + Del_Update)" if d in override_dates else "QaaS Hist"
        )

    col_cfg = {
        "reporting_date": st.column_config.TextColumn("Date"),
        "ph_in_count": st.column_config.NumberColumn("PH-in", format="%d"),
        "forward_delivered_count": st.column_config.NumberColumn("Forward Delivered", format="%d"),
        "rto_delivered_count": st.column_config.NumberColumn("RTO to Seller", format="%d"),
        "source_note": st.column_config.TextColumn("Forward Source"),
    }
    st.dataframe(table_df, column_config=col_cfg, use_container_width=True, hide_index=True)


def main() -> None:
    cfg = load_config()
    delivered_df, pendency_df, dod_df, metadata = load_dashboard_data(
        _mtime("data/ext_delivered_last30d.csv"),
        _mtime("data/ext_open_pendency_pivot.csv"),
        _mtime("data/ext_pendency_dod_daily.csv"),
        _mtime("data/metadata.json"),
    )

    refresh_title_date = metadata.get("refresh_date_title", datetime.now(IST).strftime("%d %b %Y"))
    pendency_total = int(metadata.get("pendency_all_total", 0))
    override_dates = set(metadata.get("applied_nl_override_dates", []))

    # ── Sidebar Controls ──────────────────────────────────────────────────────
    with st.sidebar:
        st.header("⚙️ EXT Ops Controls")
        st.caption("Schema: `bigfoot_external_neo` · Queue: `core-logistics-t` · TZ: `Asia/Kolkata`")

        if st.button("🔄 Pull Fresh Data (FDP / QaaS)", use_container_width=True, type="primary"):
            with st.spinner("Running scraper.py against FDP / QaaS BigQuery..."):
                proc = subprocess.run(
                    [sys.executable, str(ROOT_DIR / "scraper.py")],
                    cwd=str(ROOT_DIR),
                    capture_output=True,
                    text=True,
                )
            if proc.returncode == 0:
                st.success("FDP refresh succeeded!")
                st.cache_data.clear()
                st.rerun()
            else:
                st.error("Scraper failed. Check logs below:")
                st.code(proc.stdout + "\n" + proc.stderr, language="text")

        if st.button("⚡ Re-apply Overrides & DoD Only", use_container_width=True):
            proc = subprocess.run(
                [sys.executable, str(ROOT_DIR / "scraper.py"), "--postprocess-only"],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
            )
            if proc.returncode == 0:
                st.success("Post-processing complete!")
                st.cache_data.clear()
                st.rerun()
            else:
                st.error(proc.stderr or proc.stdout)

        st.divider()

        # Excel Workbook Export (Playbook Section 2 & 4.7)
        if not delivered_df.empty and not pendency_df.empty:
            date_tag = datetime.now(IST).strftime("%Y%m%d")
            xlsx_bytes = build_excel_bytes(delivered_df, pendency_df, dod_df, metadata)
            st.download_button(
                label=f"📥 Export Excel ({date_tag})",
                data=xlsx_bytes,
                file_name=f"EXT_ops_phin_delivered_pendency_{date_tag}.xlsx",
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )

        st.divider()
        with st.expander("🛠️ Manual CSV Upload Fallback"):
            st.caption("Upload QaaS CSVs manually if VPN / Playwright is unavailable, then click Re-apply Overrides.")
            up_deliv = st.file_uploader("Delivered 30d CSV", type=["csv"], key="up_deliv")
            up_pend = st.file_uploader("Pendency Pivot CSV", type=["csv"], key="up_pend")
            if st.button("Save Uploaded CSVs", use_container_width=True):
                if up_deliv is not None:
                    (ROOT_DIR / "data" / "ext_delivered_last30d.csv").write_bytes(up_deliv.getvalue())
                if up_pend is not None:
                    (ROOT_DIR / "data" / "ext_open_pendency_pivot.csv").write_bytes(up_pend.getvalue())
                subprocess.run(
                    [sys.executable, str(ROOT_DIR / "scraper.py"), "--postprocess-only"],
                    cwd=str(ROOT_DIR),
                )
                st.cache_data.clear()
                st.rerun()

        with st.expander("📋 Configured NL Overrides"):
            ov_map = cfg.get("overrides", {}).get("nl_forward_delivered", {})
            if ov_map:
                st.json(ov_map)
            else:
                st.caption("No manual overrides configured in config.yaml.")

    st.title(f"EXT operations — {refresh_title_date} refresh")
    st.caption(
        "Ekart Externalisation (EXT) Ops Canvas · Non-Large + Large rolling 30d PH-in / Delivered / RTO · "
        "Open Pendency Pivot (Oct–Dec intake) · Run-over-Run Cohort DoD"
    )

    # ── Main Views (Matching Playbook Section 1) ──────────────────────────────
    tab_deliv, tab_pend, tab_dod, tab_sql = st.tabs(
        [
            "🚚 Delivered Volumes (30d)",
            "📊 Open Pendency Pivot (Oct–Dec)",
            "📈 Day-on-Day Cohort Total",
            "🧾 Canonical SQL & Definitions",
        ]
    )

    # View 1: Delivered Volumes (Sub-tabs NL, Large, Combined)
    with tab_deliv:
        sub_nl, sub_large, sub_all = st.tabs(["Non-Large (NL)", "Large", "Combined (NL + Large)"])
        with sub_nl:
            nl_df = delivered_df[delivered_df["supply_chain_type"] == "NL"] if not delivered_df.empty else pd.DataFrame()
            render_delivered_chain_tab(nl_df, "NL", override_dates)
        with sub_large:
            lg_df = delivered_df[delivered_df["supply_chain_type"] == "Large"] if not delivered_df.empty else pd.DataFrame()
            render_delivered_chain_tab(lg_df, "Large", set())
        with sub_all:
            if not delivered_df.empty:
                comb_df = (
                    delivered_df.groupby("reporting_date", as_index=False)[
                        ["ph_in_count", "forward_delivered_count", "rto_delivered_count"]
                    ]
                    .sum()
                )
                render_delivered_chain_tab(comb_df, "Combined EXT (NL + Large)", set())
            else:
                st.info("No delivered data found.")

    # View 2: Open Pendency Pivot (Oct-Dec + All)
    with tab_pend:
        st.subheader("Open Pendency Pivot (`Final_Status` × Intake Month)")
        st.caption("Intake cohort: `2026-10-01` → yesterday IST (`Asia/Kolkata`). Carrier `FSD` or type `rvp`.")

        if pendency_df.empty:
            st.warning("No pendency pivot CSV loaded yet.")
        else:
            month_cols = [c for c in pendency_df.columns if c not in ("Final_Status", "All")]

            # Summary KPI cards by status
            kpi_cols = st.columns(len(pendency_df))
            for idx, (_, r) in enumerate(pendency_df.iterrows()):
                label = str(r["Final_Status"])
                val = int(r["All"])
                share = (val / pendency_total * 100.0) if pendency_total > 0 and label != "All" else 100.0
                kpi_cols[idx].metric(
                    label=f"{label} (All)" if label != "All" else "TOTAL OPEN PENDENCY",
                    value=f"{val:,}",
                    delta=f"{share:.1f}% of cohort" if label != "All" else f"Oct–Dec Cohort",
                    delta_color="off",
                )

            view_mode = st.radio(
                "Display Values:",
                ["Absolute Shipment Counts", "% Share of Column (Month)"],
                horizontal=True,
            )

            if view_mode == "Absolute Shipment Counts":
                num_cfg = {
                    c: st.column_config.NumberColumn(c, format="%d")
                    for c in [*month_cols, "All"]
                }
                st.dataframe(
                    pendency_df,
                    column_config={"Final_Status": st.column_config.TextColumn("Final_Status"), **num_cfg},
                    use_container_width=True,
                    hide_index=True,
                )
            else:
                pct_df = pendency_df.copy()
                all_row_vals = pendency_df[pendency_df["Final_Status"] == "All"].iloc[0]
                for col in [*month_cols, "All"]:
                    denom = float(all_row_vals[col]) if float(all_row_vals[col]) > 0 else 1.0
                    pct_df[col] = (pendency_df[col].astype(float) / denom * 100.0).round(2)
                pct_cfg = {
                    c: st.column_config.NumberColumn(c, format="%.2f%%")
                    for c in [*month_cols, "All"]
                }
                st.dataframe(
                    pct_df,
                    column_config={"Final_Status": st.column_config.TextColumn("Final_Status"), **pct_cfg},
                    use_container_width=True,
                    hide_index=True,
                )

    # View 3: Day-on-Day Cohort Total
    with tab_dod:
        st.subheader("Day-on-Day Cohort Total (`ext_pendency_dod_daily.csv`)")
        st.caption("History of pivot run `All` total; `dod_change` = vs previous stored run (not network EOD).")

        if dod_df.empty:
            st.warning("No DoD history rows available yet.")
        else:
            dod_sorted = dod_df.sort_values("snapshot_date", ascending=True).copy()
            dod_sorted["dod_change_num"] = pd.to_numeric(dod_sorted["dod_change"], errors="coerce")

            latest_dod = dod_sorted.iloc[-1]
            d1, d2, d3 = st.columns(3)
            d1.metric("Latest Snapshot Date (IST)", str(latest_dod["snapshot_date"]))
            d2.metric(
                "Current Total Pendency",
                f"{int(latest_dod['total_pendency']):,}",
                None if pd.isna(latest_dod["dod_change_num"]) else f"{int(latest_dod['dod_change_num']):+,} vs prev run",
                delta_color="inverse",
            )
            d3.metric("Tracked Runs", f"{len(dod_sorted)}")

            display_dod = dod_sorted.sort_values("snapshot_date", ascending=False)[
                ["snapshot_date", "total_pendency", "dod_change_num", "source"]
            ].rename(columns={"dod_change_num": "dod_change"})

            st.dataframe(
                display_dod,
                column_config={
                    "snapshot_date": st.column_config.TextColumn("Snapshot Date (IST)"),
                    "total_pendency": st.column_config.NumberColumn("Total Pendency", format="%d"),
                    "dod_change": st.column_config.NumberColumn("DoD Change", format="%+d"),
                    "source": st.column_config.TextColumn("Source"),
                },
                use_container_width=True,
                hide_index=True,
            )

    # View 4: Canonical SQL & Playbook Definitions
    with tab_sql:
        st.markdown(
            """
            ### Metric & Exclusion Guardrails
            - **Merchant / Seller Exclusions (Both Chains):** `Non-FA, FA, WSR, MYN, MYS, FKW, FKH, MYE, MP_FBF_SELLER, MP_NON_FBF_SELLER, SF2, SF3, SF4` (plus `SF6, SF7` on `lastmile_tasklist_base_fact`).
            - **Timezone:** `Asia/Kolkata` (`IST`) everywhere; `D-1` = `DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)`.
            - **Pendency Cohort:** `20261001` → yesterday IST (Sep closed); open statuses `Open`, `Open-RTO`, `rejected_by_seller`, `Open RVP`.
            """
        )
        c_sql1, c_sql2 = st.columns(2)
        with c_sql1:
            st.subheader("`queries/ext_delivered_last30d.sql`")
            p1 = ROOT_DIR / "queries" / "ext_delivered_last30d.sql"
            if p1.exists():
                st.code(p1.read_text(encoding="utf-8"), language="sql")
        with c_sql2:
            st.subheader("`queries/ext_open_pendency_pivot_sep_nov.sql`")
            p2 = ROOT_DIR / "queries" / "ext_open_pendency_pivot_sep_nov.sql"
            if p2.exists():
                st.code(p2.read_text(encoding="utf-8"), language="sql")


if __name__ == "__main__":
    main()
