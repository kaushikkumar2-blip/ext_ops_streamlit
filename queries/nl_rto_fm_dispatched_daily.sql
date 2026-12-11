WITH bounds AS (
    SELECT
        CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 30 DAY)) AS INT64) AS start_key,
        CAST(FORMAT_DATE('%Y%m%d', DATE_SUB(CURRENT_DATE('Asia/Kolkata'), INTERVAL 1 DAY)) AS INT64) AS end_key
),
dispatched AS (
    SELECT
        data.returnRequest_id AS return_request_id,
        CAST(FORMAT_DATETIME('%Y%m%d', data.updatedAt) AS INT64) AS reporting_date_key
    FROM bigfoot_snapshot.dart_wsr_scp_ekl_firstmilereturnrequesthistories_1_view_total
    CROSS JOIN bounds b
    WHERE data.newStatus = 'dispatched_to_seller'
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
    d.reporting_date_key,
    COUNT(DISTINCT f.return_tracking_id) AS rto_delivered_count
FROM dispatched d
INNER JOIN fm_req f ON d.return_request_id = f.return_request_id
WHERE UPPER(CAST(f.return_type AS STRING)) = 'RTO'
  AND SUBSTR(f.return_tracking_id, 1, 3) NOT IN (
      'Non', 'FA', 'WSR', 'MYN', 'MYS', 'FKW', 'FKH', 'MYE',
      'MP_', 'SF2', 'SF4', 'SF6', 'SF7', 'FMP', 'FKM'
  )
  AND NOT REGEXP_CONTAINS(SUBSTR(f.return_tracking_id, 1, 3), r'^[0-9]+$')
GROUP BY d.reporting_date_key
ORDER BY reporting_date_key;