-- 退货漏斗逐级分母：收货率分母为已寄出，验收通过率分母为已收货
SELECT
    region,
    SUM(CASE WHEN status IN (5, 6, 7, 8, 9) THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN status IN (4, 5, 6, 7, 8, 9) THEN 1 ELSE 0 END), 0) AS receive_rate,
    SUM(CASE WHEN status IN (6, 8, 9) THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN status IN (5, 6, 7, 8, 9) THEN 1 ELSE 0 END), 0) AS accept_rate
FROM dwd_return_apply
WHERE delete_flag = 0
  AND apply_time >= '2026-11-01'
  AND apply_time < '2026-12-01'
GROUP BY region
