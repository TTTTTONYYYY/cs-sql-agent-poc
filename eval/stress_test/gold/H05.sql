-- H05: 关联坐席维表区分人机并取区域，排除申诉推翻记录
SELECT
    p.region,
    AVG(q.qa_score * 1.0) AS avg_qa_score,
    SUM(CASE WHEN q.has_fatal_error = 1 THEN 1 ELSE 0 END) * 1.0 / NULLIF(COUNT(*), 0) AS fatal_error_rate
FROM dwd_qa_inspection q
JOIN dim_agent_profile p
    ON q.agent_id = p.agent_id
WHERE q.is_appealed_overturned = 0
  AND p.is_ai_bot = 0
  AND q.qa_date >= '2026-11-01'
  AND q.qa_date < '2026-12-01'
GROUP BY p.region
