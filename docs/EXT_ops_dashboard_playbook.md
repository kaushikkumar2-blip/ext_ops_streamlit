# EXT operations dashboard — playbook

Ekart **externalisation (EXT)** ops canvas: **Non-Large + Large** daily PH-in / delivered / RTO, **open pendency** pivot (Sep–Dec intake), and **run-over-run cohort DoD**. Data is **not** fetched live in the UI; it is **embedded CSV** in a Cursor Canvas file, refreshed from FDP QaaS (BigQuery) on a schedule or on demand.

**IST** is used everywhere: “yesterday” = `DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)`.

---

## 1. What you see in the UI

| View | Content |
|------|---------|
| **Delivered volumes** | Sub-tabs **NL** and **Large**; columns: date, PH-in, forward delivered, RTO to seller. Rolling **last 30 calendar days** through D-1. |
| **Open pendency** | Pivot: `Final_Status` × intake months **Sep–Dec** + **All**. Intake cohort **2026-09-01 → yesterday**. |
| **Day-on-day cohort total** | History of pivot run **All** total (`ext_pendency_dod_daily.csv`); DoD = vs **previous stored run** (not network EOD). |

Green **Callout** shows `DATA_BUILD`, `PENDENCY_ALL_TOTAL`, and `LAST_REFRESHED` — bump these on every refresh so you can tell stale Canvas tabs.

---

## 2. Canonical files

| Role | Path |
|------|------|
| **Canvas (use this tab)** | `~/.cursor/projects/empty-window/canvases/ext-ops-live.canvas.tsx` |
| **Canvas (mirror)** | `~/.cursor/projects/empty-window/canvases/ext-ops-dashboard.canvas.tsx` |
| **SQL — delivered** | Agent store: `.../905ca25c-.../files/ext_delivered_last30d.sql` |
| **SQL — pendency pivot** | `.../ext_open_pendency_pivot_sep_nov.sql` |
| **SQL — pendency total only** | `.../ext_pendency_total_open.sql` (same scope, single count) |
| **DoD log (agent)** | `.../t8009257-.../files/ext_pendency_dod_daily.csv` |
| **Optional merge helper** | `.../t8009257-.../files/ext_pendency_snapshot_merge.py` |
| **Excel export** | `~/Downloads/build_ext_ops_excel.py` → `EXT_ops_phin_delivered_pendency_YYYYMMDD.xlsx` |

---

## 3. FDP / QaaS

- **Engine:** BigQuery  
- **Team / queue:** `core-logistics-t`  
- **Schema:** `bigfoot_external_neo`  
- **Result URL pattern:** `http://fdp.fkinternal.com/query/result/<query_handle>`

Run both SQL files daily (or when refreshing the dashboard). Poll until `SUCCESSFUL`, then download CSV from QaaS or use `fetch_query_results` via FDP MCP.

---

## 4. Daily refresh checklist

1. Run **`ext_delivered_last30d.sql`** and **`ext_open_pendency_pivot_sep_nov.sql`** on QaaS (BigQuery).
2. Fetch CSVs. Expected delivered columns:  
   `supply_chain_type,reporting_date,reporting_date_key,ph_in_count,forward_delivered_count,rto_delivered_count`
3. **NL forward override (manual):** For **2026-12-02 … 2026-12-06**, replace NL `forward_delivered_count` with **Delivered + Delivery_Update** combined counts (ops source), not hist-only:

   | Date | NL forward delivered (combined) |
   |------|----------------------------------|
   | 2026-12-02 | 155,528 |
   | 2026-12-03 | 160,842 |
   | 2026-12-04 | 161,021 |
   | 2026-12-05 | 156,879 |
   | 2026-12-06 | 145,196 |

   Other dates: use QaaS as-is (hist may lag 0 on recent days until table catches up).

4. **Pendency DoD:** From pivot CSV, read row `Final_Status = All`, column `All`. Append to `ext_pendency_dod_daily.csv`:

   ```csv
   snapshot_date,total_pendency,dod_change,source
   ```

   - `snapshot_date` = **today** (run day, IST).  
   - `dod_change` = today’s `All` − previous row’s `total_pendency` (blank on first row).

5. **Patch both canvas files** — update these constants at the top:

   | Constant | Action |
   |----------|--------|
   | `QAAS_DELIVERED` | New query handle URL |
   | `QAAS_PENDENCY` | New query handle URL |
   | `CSV` | Full delivered CSV (with overrides) |
   | `PENDENCY_CSV` | Full pendency pivot CSV |
   | `SNAPSHOT_DOD_CSV` | Full DoD log including new line |
   | `PENDENCY_ALL_TOTAL` | Integer from pivot `All` row |
   | `LAST_REFRESHED` | e.g. `10 Dec 2026 · 12:12 IST` |
   | `DATA_BUILD` | e.g. `20261210-1212` |
   | `<H1>` title | `EXT operations — <date> refresh` |

6. Open **`ext-ops-live.canvas.tsx`** in Canvas (close old tab if preview looks stale).

7. **Exports (optional):**

   ```bash
   # CSV copies
   # Save delivered / pendency / dod CSVs to ~/Downloads with dated names.

   # Excel
   python3 ~/Downloads/build_ext_ops_excel.py
   ```

---

## 5. Metric definitions (delivered)

### Non-Large (NL)

| Metric | Source |
|--------|--------|
| PH-in | `scp_fsgde_ns__externalisation_l1_scala_fact`, `shipment_received_at_origin_date_key`, forward only (no RVP) |
| Forward delivered | `scp_ekl__externalisation_history_l0_hive_fact`, `shipment_delivered_at_date_key`, `ekl_shipment_type = forward` |
| RTO delivered | `scp_fsgde_ns__externalisation_base_l0_scala_fact`, `rto_complete_date_key`, approved/unapproved RTO |

### Large

| Metric | Source |
|--------|--------|
| PH-in | `scp_fsgde_ns__e2e_shipping_l0_scala_fact`, `final_ph_in_date_key` |
| Forward delivered | Same table, `status = shipmentdelivered`, forward |
| RTO delivered | RTO cohort on e2e (120d create window); delivery date `COALESCE(first_mile_returns.returned_to_seller_time, lastmile_tasklist large runsheet del_pickup)` |

**Seller / merchant exclude list (both chains):**  
`Non-FA, FA, WSR, MYN, MYS, FKW, FKH, MYE, MP_FBF_SELLER, MP_NON_FBF_SELLER, SF2, SF3, SF4`

---

## 6. Pendency definitions

- **Intake start:** fixed `20260901`; **intake end:** yesterday IST (`bounds.end_key` in SQL).
- **Intake date:** forward → origin receive; RVP → pickup complete (datetime or first MH receive fallback).
- **Open statuses:** `Open`, `Open-RTO`, `rejected_by_seller`, `Open RVP`.
- **Scope:** L1 types forward / rvp / merchant_return / approved_rto; carrier **FSD** or type **rvp**; same seller exclusions.
- **Close logic:** hist delivered date, RTO/reverse complete, status CASE (incl. delivery_update), lost/pickup_cancelled → closed.
- **Pivot columns:** intake month `DIV(intake_date_key, 100)` → Sep/Oct/Nov/Dec.

---

## 7. Canvas embed shape

The React canvas parses three backtick CSV blocks inside the component (not at module load):

- `const CSV` — delivered long format (NL + Large rows).
- `const PENDENCY_CSV` — pendency pivot.
- `const SNAPSHOT_DOD_CSV` — DoD log.

Parsing is simple `split(",")` — **no quoted fields**. Keep CSV numeric and avoid commas in status names.

---

## 8. SQL — delivered (`ext_delivered_last30d.sql`)

```sql
WITH date_spine AS (
    SELECT
        full_date AS reporting_date,
        date_dim_key AS reporting_date_key
    FROM bigfoot_external_neo.scp_oms__date_dim_fact
    WHERE date_dim_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
),
nl_ph_in AS (
    SELECT
        shipment_received_at_origin_date_key AS reporting_date_key,
        COUNT(DISTINCT vendor_tracking_id) AS ph_in_count
    FROM bigfoot_external_neo.scp_fsgde_ns__externalisation_l1_scala_fact
    WHERE seller_type NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
      AND LOWER(ekl_shipment_type) NOT IN ('rvp')
      AND shipment_received_at_origin_date_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY shipment_received_at_origin_date_key
),
nl_fwd_del AS (
    SELECT
        shipment_delivered_at_date_key AS reporting_date_key,
        COUNT(DISTINCT vendor_tracking_id) AS forward_delivered_count
    FROM bigfoot_external_neo.scp_ekl__externalisation_history_l0_hive_fact
    WHERE seller_type NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
      AND LOWER(ekl_shipment_type) = 'forward'
      AND shipment_delivered_at_date_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY shipment_delivered_at_date_key
),
nl_rto_del AS (
    SELECT
        rto_complete_date_key AS reporting_date_key,
        COUNT(DISTINCT vendor_tracking_id) AS rto_delivered_count
    FROM bigfoot_external_neo.scp_fsgde_ns__externalisation_base_l0_scala_fact
    WHERE seller_type NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
      AND LOWER(ekl_shipment_type) IN ('approved_rto', 'unapproved_rto')
      AND rto_complete_date_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY rto_complete_date_key
),
large_ph_in AS (
    SELECT
        final_ph_in_date_key AS reporting_date_key,
        COUNT(DISTINCT tracking_id) AS ph_in_count
    FROM bigfoot_external_neo.scp_fsgde_ns__e2e_shipping_l0_scala_fact
    WHERE merchant_code NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
      AND LOWER(ekl_shipment_type) NOT IN ('rvp')
      AND final_ph_in_date_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY final_ph_in_date_key
),
large_fwd_del AS (
    SELECT
        delivered_date_key AS reporting_date_key,
        COUNT(DISTINCT tracking_id) AS forward_delivered_count
    FROM bigfoot_external_neo.scp_fsgde_ns__e2e_shipping_l0_scala_fact
    WHERE merchant_code NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
      AND LOWER(ekl_shipment_type) = 'forward'
      AND LOWER(status) = 'shipmentdelivered'
      AND delivered_date_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY delivered_date_key
),
large_rto_base AS (
    SELECT DISTINCT tracking_id
    FROM bigfoot_external_neo.scp_fsgde_ns__e2e_shipping_l0_scala_fact
    WHERE merchant_code NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
      AND LOWER(ekl_shipment_type) = 'rto'
      AND rto_create_date_key >= CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 120 DAY)) AS INT64)
),
large_ph_rto AS (
    SELECT
        returntrackingid AS tracking_id,
        SAFE_CAST(REPLACE(SUBSTR(CAST(MIN(returned_to_seller_time) AS STRING), 1, 10), '-', '') AS INT64) AS rto_delivered_date_key
    FROM bigfoot_external_neo.scp_fsgde_ns__first_mile_returns_fact
    WHERE UPPER(return_type) = 'RTO' AND returned_to_seller_time IS NOT NULL
    GROUP BY returntrackingid
),
large_dh_rto AS (
    SELECT
        vendor_tracking_id AS tracking_id,
        SAFE_CAST(REPLACE(SUBSTR(CAST(MAX(del_pickup_datetime) AS STRING), 1, 10), '-', '') AS INT64) AS rto_delivered_date_key
    FROM bigfoot_external_neo.scp_fsgde_ns__lastmile_tasklist_base_fact
    WHERE seller_type NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4','SF6','SF7')
      AND LOWER(facility_type) = 'large'
      AND LOWER(tasklist_type) = 'runsheet'
      AND LOWER(current_status) = 'delivered'
      AND LOWER(shipment_type) IN ('rto', 'approved_rto', 'unapproved_rto')
      AND del_pickup_datetime IS NOT NULL
      AND tasklist_created_date_key >= CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 120 DAY)) AS INT64)
    GROUP BY vendor_tracking_id
),
large_rto_del AS (
    SELECT
        COALESCE(ph.rto_delivered_date_key, dh.rto_delivered_date_key) AS reporting_date_key,
        COUNT(DISTINCT b.tracking_id) AS rto_delivered_count
    FROM large_rto_base b
    LEFT JOIN large_ph_rto ph ON b.tracking_id = ph.tracking_id
    LEFT JOIN large_dh_rto dh ON b.tracking_id = dh.tracking_id
    WHERE COALESCE(ph.rto_delivered_date_key, dh.rto_delivered_date_key)
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY reporting_date_key
)
SELECT
    'NL' AS supply_chain_type,
    dt.reporting_date,
    dt.reporting_date_key,
    COALESCE(p.ph_in_count, 0) AS ph_in_count,
    COALESCE(f.forward_delivered_count, 0) AS forward_delivered_count,
    COALESCE(r.rto_delivered_count, 0) AS rto_delivered_count
FROM date_spine dt
LEFT JOIN nl_ph_in p ON dt.reporting_date_key = p.reporting_date_key
LEFT JOIN nl_fwd_del f ON dt.reporting_date_key = f.reporting_date_key
LEFT JOIN nl_rto_del r ON dt.reporting_date_key = r.reporting_date_key
UNION ALL
SELECT
    'Large' AS supply_chain_type,
    dt.reporting_date,
    dt.reporting_date_key,
    COALESCE(p.ph_in_count, 0) AS ph_in_count,
    COALESCE(f.forward_delivered_count, 0) AS forward_delivered_count,
    COALESCE(r.rto_delivered_count, 0) AS rto_delivered_count
FROM date_spine dt
LEFT JOIN large_ph_in p ON dt.reporting_date_key = p.reporting_date_key
LEFT JOIN large_fwd_del f ON dt.reporting_date_key = f.reporting_date_key
LEFT JOIN large_rto_del r ON dt.reporting_date_key = r.reporting_date_key
ORDER BY reporting_date_key, supply_chain_type;
```

---

## 9. SQL — open pendency pivot (`ext_open_pendency_pivot_sep_nov.sql`)

```sql
-- EXT Open Pendency Pivoted (intake from 2026-09-01 through yesterday IST, PH-in / RVP pickup)
WITH bounds AS (
  SELECT
    20260901 AS start_key,
    CAST(
      FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY))
      AS INT64
    ) AS end_key
),
ext_excl AS (
  SELECT typ FROM UNNEST([
    'Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE',
    'MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4'
  ]) AS typ
),
nl_deliv AS (
  SELECT
    vendor_tracking_id,
    MAX(NULLIF(shipment_delivered_at_date_key, 0)) AS delivered_date_key
  FROM bigfoot_external_neo.scp_ekl__externalisation_history_l0_hive_fact
  WHERE seller_type NOT IN (SELECT typ FROM ext_excl)
    AND shipment_delivered_at_date_key >= 20260901
  GROUP BY 1
),
base_ship AS (
  SELECT
    s.vendor_tracking_id,
    s.intake_date_key,
    DIV(s.intake_date_key, 100) AS intake_ym,
    s.Final_Status
  FROM (
    SELECT
      l.vendor_tracking_id,
      CASE
        WHEN LOWER(l.ekl_shipment_type) = 'rvp' THEN COALESCE(
          CAST(
            FORMAT_DATE(
              '%Y%m%d',
              DATE(COALESCE(l.rvp_pickup_completed_datetime_new, l.rvp_pickup_completed_datetime))
            )
            AS INT64
          ),
          NULLIF(l.first_mh_tc_receive_date_key, 0)
        )
        ELSE NULLIF(l.shipment_received_at_origin_date_key, 0)
      END AS intake_date_key,
      CASE
        WHEN d.delivered_date_key IS NOT NULL THEN 'delivered'
        WHEN NULLIF(l.rto_complete_date_key, 0) IS NOT NULL
          OR NULLIF(l.reverse_complete_date_key, 0) IS NOT NULL THEN 'returned_to_seller'
        WHEN LOWER(l.shipment_current_status) IN ('lost', 'pickup_cancelled') THEN 'closed'
        WHEN LOWER(l.shipment_current_status) IN ('delivered', 'delivery_update')
          AND LOWER(l.ekl_shipment_type) = 'approved_rto' THEN 'returned_to_seller'
        WHEN LOWER(l.shipment_current_status) IN ('delivered', 'delivery_update') THEN 'delivered'
        WHEN LOWER(l.shipment_current_status) = 'returned_to_seller'
          OR LOWER(l.return_mp_current_status) = 'returned_to_seller' THEN 'returned_to_seller'
        WHEN LOWER(l.shipment_current_status) = 'rejected_by_seller'
          OR (LOWER(l.ekl_shipment_type) != 'rvp' AND LOWER(l.return_mp_current_status) = 'rejected_by_seller')
          THEN 'rejected_by_seller'
        WHEN LOWER(l.ekl_shipment_type) = 'rvp' THEN 'Open RVP'
        WHEN LOWER(l.ekl_shipment_type) = 'approved_rto' THEN 'Open-RTO'
        ELSE 'Open'
      END AS Final_Status
    FROM bigfoot_external_neo.scp_fsgde_ns__externalisation_l1_scala_fact l
    LEFT JOIN nl_deliv d USING (vendor_tracking_id)
    WHERE l.vendor_tracking_id IS NOT NULL
      AND LOWER(l.ekl_shipment_type) IN ('forward', 'rvp', 'merchant_return', 'approved_rto')
      AND l.seller_type NOT IN (SELECT typ FROM ext_excl)
      AND (
        UPPER(l.shipment_carrier) = 'FSD'
        OR LOWER(l.ekl_shipment_type) = 'rvp'
      )
  ) s
  CROSS JOIN bounds b
  WHERE s.intake_date_key IS NOT NULL
    AND s.intake_date_key BETWEEN b.start_key AND b.end_key
),
open_pendency AS (
  SELECT vendor_tracking_id, intake_ym, Final_Status
  FROM base_ship
  WHERE Final_Status IN ('Open', 'Open-RTO', 'rejected_by_seller', 'Open RVP')
),
pivoted AS (
  SELECT
    Final_Status,
    COUNT(DISTINCT IF(intake_ym = 202609, vendor_tracking_id, NULL)) AS September,
    COUNT(DISTINCT IF(intake_ym = 202610, vendor_tracking_id, NULL)) AS October,
    COUNT(DISTINCT IF(intake_ym = 202611, vendor_tracking_id, NULL)) AS November,
    COUNT(DISTINCT IF(intake_ym = 202612, vendor_tracking_id, NULL)) AS December,
    COUNT(DISTINCT vendor_tracking_id) AS `All`
  FROM open_pendency
  GROUP BY 1
  UNION ALL
  SELECT
    'All' AS Final_Status,
    COUNT(DISTINCT IF(intake_ym = 202609, vendor_tracking_id, NULL)) AS September,
    COUNT(DISTINCT IF(intake_ym = 202610, vendor_tracking_id, NULL)) AS October,
    COUNT(DISTINCT IF(intake_ym = 202611, vendor_tracking_id, NULL)) AS November,
    COUNT(DISTINCT IF(intake_ym = 202612, vendor_tracking_id, NULL)) AS December,
    COUNT(DISTINCT vendor_tracking_id) AS `All`
  FROM open_pendency
)
SELECT Final_Status, September, October, November, December, `All`
FROM pivoted
ORDER BY
  CASE Final_Status
    WHEN 'Open' THEN 1
    WHEN 'Open-RTO' THEN 2
    WHEN 'rejected_by_seller' THEN 3
    WHEN 'Open RVP' THEN 4
    WHEN 'All' THEN 5
  END;
```

---

## 10. Recreate from scratch

1. Save both SQL files and validate on QaaS.  
2. Copy `ext-ops-live.canvas.tsx` from repo or duplicate `ext-ops-dashboard.canvas.tsx`.  
3. Paste fresh CSV into `CSV`, `PENDENCY_CSV`, `SNAPSHOT_DOD_CSV`; set metadata constants and QaaS URLs.  
4. Open the `.canvas.tsx` in Cursor Canvas preview.  

To automate refresh later, wire the same steps in a script (QaaS API or FDP MCP) + string replace on the three CSV blocks — same pattern used in ops refreshes.

---

## 11. Latest snapshot (10 Dec 2026 embed)

| Item | Value |
|------|--------|
| Delivered through | 2026-12-09 |
| Pendency All | 2,027,022 |
| QaaS delivered | `3bbdc9a7af5a182d7c6f59699e05bd26` |
| QaaS pendency | `583fa8e404753ee13931733208970045` |
| `DATA_BUILD` | `20261210-1212` |

---

*Generated for EXT ops canvas maintenance. Update section 11 and the NL override table when definitions or manual fixes change.*