-- 用户创建、非差评专项；分流率分母含 NO_AI，解决率分母只含分流给 AI 的工单
SELECT
    region,
    SUM(CASE WHEN ai_status IN ('AI_ROUTED', 'AI_HANDOFF', 'AI_SOLVED') THEN 1 ELSE 0 END) * 1.0
        / NULLIF(COUNT(*), 0) AS route_rate,
    SUM(CASE WHEN ai_status = 'AI_SOLVED' THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN ai_status IN ('AI_ROUTED', 'AI_HANDOFF', 'AI_SOLVED') THEN 1 ELSE 0 END), 0) AS ai_solve_rate
FROM dwd_ticket_base
WHERE create_role = 'user'
  AND scenario <> 'bad_review'
  AND dt >= '2026-11-01'
  AND dt < '2026-12-01'
GROUP BY region
