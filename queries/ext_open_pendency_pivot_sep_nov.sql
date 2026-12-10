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
