-- 追问只看国内：严格保留评价提交日 eval_date 与工单必加过滤
SELECT
    region,
    SUM(CASE WHEN csat_score IN (4, 5) THEN 1 ELSE 0 END) * 1.0
        / NULLIF(COUNT(*), 0) AS ai_csat_rate
FROM dwd_ticket_base
WHERE create_role = 'user'
  AND scenario <> 'bad_review'
  AND ai_status = 'AI_SOLVED'
  AND csat_score BETWEEN 1 AND 5
  AND eval_date >= '2026-11-01'
  AND eval_date < '2026-12-01'
  AND region = 'CN'
GROUP BY region
