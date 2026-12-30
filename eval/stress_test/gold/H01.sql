-- H01: 最新快照 MAX(dt) + 1:N 备件明细预聚合 + 无领料单备件成本记 0 + 耗时禁止填 0
WITH part_agg AS (
    SELECT
        repair_id,
        SUM(part_qty * unit_cost_usd) AS part_cost_usd
    FROM dwd_repair_part_usage
    GROUP BY repair_id
)
SELECT
    r.region,
    AVG(COALESCE(p.part_cost_usd, 0)) AS avg_part_cost_usd,
    AVG((UNIX_TIMESTAMP(r.finish_time) - UNIX_TIMESTAMP(r.receive_time)) / 3600.0) AS avg_repair_hours
FROM dwd_repair_center_order r
LEFT JOIN part_agg p
    ON r.repair_id = p.repair_id
WHERE r.dt = (SELECT MAX(dt) FROM dwd_repair_center_order)
  AND r.repair_status NOT IN ('CANCELLED')
  AND r.repair_status = 'FINISHED'
  AND r.is_warranty = 1
  AND r.receive_time IS NOT NULL
  AND r.finish_time IS NOT NULL
  AND r.receive_time >= '2026-11-01'
  AND r.receive_time < '2026-12-01'
GROUP BY r.region
