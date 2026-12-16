-- EXT Delivered Volumes: NL + Large rolling last 30 calendar days through D-1 (IST)
WITH date_spine AS (
    SELECT
        full_date AS reporting_date,
        date_dim_key AS reporting_date_key
    FROM bigfoot_external_neo.scp_oms__date_dim_fact
    WHERE date_dim_key
          BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64)
              AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
),
-- NL PH-in incl. RVP (RVP anchored on pickup-completed date, as in pendency intake)
nl_ph_in AS (
    SELECT
        intake_date_key AS reporting_date_key,
        COUNT(DISTINCT vendor_tracking_id) AS ph_in_count
    FROM (
        SELECT
            vendor_tracking_id,
            CASE
            WHEN LOWER(ekl_shipment_type) = 'rvp' THEN COALESCE(
                CAST(FORMAT_DATE('%Y%m%d', DATE(COALESCE(rvp_pickup_completed_datetime_new, rvp_pickup_completed_datetime))) AS INT64),
                NULLIF(first_mh_tc_receive_date_key, 0)
            )
            ELSE NULLIF(shipment_received_at_origin_date_key, 0)
        END AS intake_date_key
        FROM bigfoot_external_neo.scp_fsgde_ns__externalisation_l1_scala_fact
        WHERE seller_type NOT IN ('Non-FA','FA','WSR','MYN','MYS','FKW','FKH','MYE','MP_FBF_SELLER','MP_NON_FBF_SELLER','SF2','SF3','SF4')
    )
    WHERE intake_date_key BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64) AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY intake_date_key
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
-- NL RTO to seller: FM return-request histories (returned_to_seller) + tracking-id client filter
nl_rto_del AS (
    WITH bounds AS (
        SELECT
            CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64) AS start_key,
            CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64) AS end_key
    ),
    returned AS (
        SELECT
            data.returnRequest_id AS return_request_id,
            CAST(FORMAT_DATETIME('%Y%m%d', data.updatedAt) AS INT64) AS reporting_date_key
        FROM bigfoot_snapshot.dart_wsr_scp_ekl_firstmilereturnrequesthistories_1_view_total
        CROSS JOIN bounds b
        WHERE data.newStatus = 'returned_to_seller'
          AND CAST(FORMAT_DATETIME('%Y%m%d', data.updatedAt) AS INT64) BETWEEN b.start_key AND b.end_key
        GROUP BY data.returnRequest_id, reporting_date_key
    ),
    fm_req AS (
        SELECT
            data.id AS return_request_id,
            ANY_VALUE(data.returnTrackingId) AS return_tracking_id,
            ANY_VALUE(data.returntype) AS return_type
        FROM bigfoot_snapshot.dart_wsr_scp_ekl_firstmilereturnrequests_1_view_total
        GROUP BY data.id
    )
    SELECT
        r.reporting_date_key,
        COUNT(DISTINCT f.return_tracking_id) AS rto_delivered_count
    FROM returned r
    INNER JOIN fm_req f ON r.return_request_id = f.return_request_id
    WHERE UPPER(CAST(f.return_type AS STRING)) IN ('RTO', 'R3PL', 'RVP')
      AND SUBSTR(f.return_tracking_id, 1, 3) NOT IN (
          'Non', 'FA', 'WSR', 'MYN', 'MYS', 'FKW', 'FKH', 'MYE',
          'MP_', 'SF2', 'SF4', 'SF6', 'SF7', 'FMP', 'FKM'
      )
      AND NOT REGEXP_CONTAINS(SUBSTR(f.return_tracking_id, 1, 3), r'^[0-9]+$')
    GROUP BY r.reporting_date_key
),
-- Large PH-in: ph_in_date_key, FSD vendors, Forward/RTO/RVP (no created_at window)
large_ph_in AS (
    SELECT
        ph_in_date_key AS reporting_date_key,
        COUNT(DISTINCT tracking_id) AS ph_in_count
    FROM bigfoot_external_neo.scp_fsgde_ns__e2e_shipping_l0_scala_fact
    WHERE vendor_code IN ('FSD_LARGE','FSD_LARGE_COD','Flipkartlogistics_Large_Reverse','FSD')
      AND merchant_code NOT IN ('FKMP','MLA')
      AND LOWER(ekl_shipment_type) IN ('forward','rto','rvp')
      AND ph_in_date_key BETWEEN CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64) AND CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64)
    GROUP BY ph_in_date_key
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
