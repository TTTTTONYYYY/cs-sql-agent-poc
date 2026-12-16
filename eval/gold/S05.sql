-- 上个月已审核申请的平均审核耗时，空审核时间不填 0
SELECT
    region,
    AVG((UNIX_TIMESTAMP(audit_time) - UNIX_TIMESTAMP(apply_time)) / 3600.0) AS avg_audit_hours
FROM dwd_return_apply
WHERE delete_flag = 0
  AND apply_time IS NOT NULL
  AND audit_time IS NOT NULL
  AND apply_time >= '2026-11-01'
  AND apply_time < '2026-12-01'
GROUP BY region
