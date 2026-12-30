-- H03: 三表关联 + 设备激活快照 MAX(dt) + 排除作废 VOID
SELECT
    SUM(CASE WHEN c.claim_status = 'APPROVED' THEN 1 ELSE 0 END) * 1.0
        / NULLIF(COUNT(*), 0) AS approve_rate,
    SUM(CASE WHEN c.claim_status = 'APPROVED' THEN c.payout_usd ELSE 0 END) AS total_approved_payout_usd
FROM dwd_warranty_claim c
JOIN dwd_device_activation a
    ON c.sn_code = a.sn_code
   AND a.dt = (SELECT MAX(dt) FROM dwd_device_activation)
JOIN dim_product_sku s
    ON a.sku_code = s.sku_code
WHERE c.claim_status <> 'VOID'
  AND c.region = 'OVERSEAS'
  AND s.product_line = 'PRINTER'
  AND c.claim_time >= '2026-11-01'
  AND c.claim_time < '2026-12-01'
