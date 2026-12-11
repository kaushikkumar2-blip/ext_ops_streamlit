-- FM / RTO: return requests with dispatched_to_seller on a given IST calendar day.
-- Set {dispatch_date_key} e.g. 20261208 (YYYYMMDD).
WITH base AS (
  SELECT
    data.returnRequest_id AS return_request_id,
    MAX(CASE WHEN data.newStatus = 'dispatched_to_seller' THEN data.updatedAt END) AS dispatched_to_seller_time,
    MIN(CASE WHEN data.newStatus = 'received_at_ph' THEN data.updatedAt END) AS ph_in_date
  FROM bigfoot_snapshot.dart_wsr_scp_ekl_firstmilereturnrequesthistories_1_view_total
  WHERE CAST(FORMAT_DATETIME('%Y%m%d', data.updatedAt, 'Asia/Kolkata') AS INT64) = {dispatch_date_key}
    AND data.newStatus = 'dispatched_to_seller'
  GROUP BY data.returnRequest_id
),
fm_req AS (
  SELECT
    data.id AS return_request_id,
    data.returnTrackingId AS return_tracking_id,
    data.returntype AS return_type
  FROM bigfoot_snapshot.dart_wsr_scp_ekl_firstmilereturnrequests_1_view_total
)
SELECT
  b.return_tracking_id AS returnTrackingId,
  a.dispatched_to_seller_time,
  c.agent_name,
  c.new_agent_id,
  seller.seller_latitude,
  seller.seller_longitude,
  c.latitude AS fe_latitude,
  c.longitude AS fe_longitude,
  b.return_type,
  LEFT(b.return_tracking_id, 3) AS client_code,
  c.rejected_by__seller_date_key,
  c.apm_flag,
  c.apm_vendor,
  c.seller_id,
  c.seller_loc_id,
  mdm.name AS ph_name,
  c.current_return_status,
  c.returned_to_seller_time,
  c.num_return_reattempt,
  c.num_seller_reattempt,
  c.num_of_ekl_reattempt,
  c.tripsheet_id,
  c.casper_employee_id,
  c.casper_apm_flag,
  c.tripsheet_clustername,
  c.undelivered_attempted_reason,
  c.first_inscan_at_ph_timestamp,
  c.last_inscan_at_ph_timestamp,
  f.shipment_value,
  d.mp_received_at_origin_date_time AS forward_ph_in,
  f.rto_create_datetime
FROM base a
LEFT JOIN fm_req b ON a.return_request_id = b.return_request_id
LEFT JOIN bigfoot_external_neo.scp_fsgde_ns__first_mile_returns_fact c
  ON b.return_request_id = c.return_request_id
LEFT JOIN bigfoot_external_neo.scp_fsgde_ns__fm_pickup_request_fact d
  ON b.return_tracking_id = d.tracking_id
LEFT JOIN bigfoot_external_neo.scp_ekl__ekart_mdm_facility_mapper_dim mdm
  ON c.source_hub_key = mdm.ekart_mdm_facility_mapper_dim_key
LEFT JOIN (
  SELECT
    vendor_tracking_id,
    shipment_value,
    rto_create_datetime
  FROM bigfoot_external_neo.scp_fsgde_ns__shipment_90_scala_fact
) f ON f.vendor_tracking_id = b.return_tracking_id
LEFT JOIN (
  SELECT
    sellerid,
    MAX(seller_latitude) AS seller_latitude,
    MAX(seller_longitude) AS seller_longitude
  FROM bigfoot_external_neo.scp_fsgde_ns__fm_tripsheet_base_fact
  GROUP BY sellerid
) seller ON c.seller_id = seller.sellerid
WHERE SUBSTR(b.return_tracking_id, 1, 3) NOT IN (
  'Non', 'FA', 'WSR', 'MYN', 'MYS', 'FKW', 'FKH', 'MYE',
  'MP_', 'SF2', 'SF4', 'SF6', 'SF7', 'FMP', 'FKM'
)
AND NOT REGEXP_CONTAINS(SUBSTR(b.return_tracking_id, 1, 3), r'^[0-9]+$');