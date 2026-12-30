-- H06: 排除培训班次，休息占比使用加权汇总
SELECT
    region,
    AVG((online_sec - break_sec) / 3600.0) AS avg_effective_online_hours,
    SUM(break_sec) * 1.0 / NULLIF(SUM(online_sec), 0) AS break_ratio
FROM dwd_agent_shift
WHERE is_training = 0
  AND dt >= '2026-11-01'
  AND dt < '2026-12-01'
GROUP BY region
