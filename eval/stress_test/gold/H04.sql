-- H04: 只查运单主表，排除软删除和异常件，缺失 sign_time 保持 NULL 不填 0
SELECT
    carrier_code,
    AVG((UNIX_TIMESTAMP(sign_time) - UNIX_TIMESTAMP(ship_time)) / 3600.0) AS avg_transit_hours
FROM dwd_waybill_track
WHERE delete_flag = 0
  AND is_exception = 0
  AND ship_time IS NOT NULL
  AND sign_time IS NOT NULL
  AND ship_time >= '2026-11-01'
  AND ship_time < '2026-12-01'
GROUP BY carrier_code
