-- 1:N 去重后再汇总退款，漏斗分母按审核通过单而不是全部申请
WITH latest_order AS (
    SELECT
        apply_id,
        refund_amount,
        refund_time,
        refund_failed,
        ROW_NUMBER() OVER (PARTITION BY apply_id ORDER BY created_at DESC, return_order_id DESC) AS rn
    FROM dwd_return_order
)
SELECT
    a.region,
    SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status <> 3 THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status IN (2, 3, 4, 5, 6, 7, 8) THEN 1 ELSE 0 END), 0) AS audit_pass_rate,
    SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status IN (4, 5, 6, 7, 8, 9) THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status <> 3 THEN 1 ELSE 0 END), 0) AS customer_ship_rate,
    SUM(CASE WHEN o.refund_failed = 0 AND o.refund_time IS NOT NULL THEN o.refund_amount ELSE 0 END) AS total_refund_amount
FROM dwd_return_apply a
LEFT JOIN latest_order o
    ON a.apply_id = o.apply_id AND o.rn = 1
WHERE a.delete_flag = 0
  AND a.apply_time >= '2026-11-01'
  AND a.apply_time < '2026-12-01'
GROUP BY a.region
