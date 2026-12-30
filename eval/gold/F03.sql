-- 追问去掉总退款金额：单表计算审核通过率与客户寄回率，保持漏斗逐级分母
SELECT
    region,
    SUM(CASE WHEN audit_time IS NOT NULL AND status <> 3 THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN audit_time IS NOT NULL AND status IN (2, 3, 4, 5, 6, 7, 8) THEN 1 ELSE 0 END), 0) AS audit_pass_rate,
    SUM(CASE WHEN audit_time IS NOT NULL AND status IN (4, 5, 6, 7, 8, 9) THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN audit_time IS NOT NULL AND status <> 3 THEN 1 ELSE 0 END), 0) AS customer_ship_rate
FROM dwd_return_apply
WHERE delete_flag = 0
  AND apply_time >= '2026-11-01'
  AND apply_time < '2026-12-01'
GROUP BY region
