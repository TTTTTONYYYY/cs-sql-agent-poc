-- H08: 财务退款总账口径，排除冲红流水 is_reversed = 0
SELECT
    region,
    SUM(CASE WHEN refund_source = 'RETURN' THEN refund_usd ELSE 0 END) AS return_refund_usd,
    SUM(CASE WHEN refund_source = 'GOODWILL' THEN refund_usd ELSE 0 END) AS goodwill_refund_usd
FROM dwd_refund_ledger
WHERE is_reversed = 0
  AND settled_time >= '2026-11-01'
  AND settled_time < '2026-12-01'
GROUP BY region
