-- 最新快照分区 MAX(dt)；12小时首响达标率分母包含未首响单据
SELECT
    region,
    SUM(
        CASE
            WHEN first_response_time IS NOT NULL
             AND (UNIX_TIMESTAMP(first_response_time) - UNIX_TIMESTAMP(submit_time)) <= 43200
            THEN 1 ELSE 0
        END
    ) * 1.0 / NULLIF(COUNT(*), 0) AS rma_12h_first_resp_rate
FROM dwd_rma_base
WHERE dt = (SELECT MAX(dt) FROM dwd_rma_base)
  AND status NOT IN (1, 5)
  AND submit_time >= '2026-11-01'
  AND submit_time < '2026-12-01'
GROUP BY region
