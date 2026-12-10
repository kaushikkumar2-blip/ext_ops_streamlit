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
