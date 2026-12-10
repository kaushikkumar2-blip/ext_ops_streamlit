# EXT Operations Dashboard (Streamlit + FDP/QaaS Scraper)

Replaces the manual Cursor `.canvas.tsx` workflow (`ext-ops-live.canvas.tsx`) with a local/server **Streamlit architecture** backed by automated FDP / QaaS BigQuery pulling (`scraper.py`).

## Project Layout

```text
ext_ops_streamlit/
├── app.py                                      # Streamlit UI (Delivered 30d, Pendency Pivot, DoD, SQL, Excel export)
├── scraper.py                                  # Playwright cookie bootstrap + QaaS REST API multi-query puller
├── excel_export.py                             # Styled .xlsx report builder (replaces build_ext_ops_excel.py)
├── config.yaml                                 # FDP endpoints, queue (core-logistics-t), NL overrides, Git config
├── requirements.txt                            # Python dependencies
├── .env.example                                # FDP_USERNAME / FDP_PASSWORD template
├── queries/
│   ├── ext_delivered_last30d.sql               # NL + Large rolling 30d PH-in / Delivered / RTO (IST)
│   └── ext_open_pendency_pivot_sep_nov.sql     # Sep–Dec Open Pendency Pivot (IST)
└── data/
    ├── ext_delivered_last30d.csv               # Latest delivered volumes (with NL overrides applied)
    ├── ext_open_pendency_pivot.csv             # Latest pendency pivot
    ├── ext_pendency_dod_daily.csv              # Run-over-run cohort DoD log
    ├── metadata.json                           # DATA_BUILD, LAST_REFRESHED, PENDENCY_ALL_TOTAL, QaaS URLs
    └── archive/                                # Dated CSV snapshots
```

## Quick Start

```bash
pip install -r requirements.txt
playwright install chrome

# 1. Configure credentials (or sign in interactively in the persistent Chrome window)
cp .env.example .env

# 2. Pull fresh data from FDP / QaaS (runs both BigQuery SQLs, applies NL overrides, appends DoD log)
python scraper.py

# 3. Launch the Streamlit dashboard
streamlit run app.py
```
