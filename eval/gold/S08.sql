-- 只统计对外公开的 AI / 人工回复，排除内部备注和系统通知
SELECT
    SUM(CASE WHEN sender_role = 'ai_agent' THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN sender_role IN ('ai_agent', 'human_agent') THEN 1 ELSE 0 END), 0) AS ai_public_reply_share,
    SUM(CASE WHEN sender_role = 'human_agent' THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN sender_role IN ('ai_agent', 'human_agent') THEN 1 ELSE 0 END), 0) AS human_public_reply_share
FROM dwd_ticket_reply
WHERE is_private = 0
  AND sender_role IN ('ai_agent', 'human_agent')
  AND reply_time >= '2026-11-01'
  AND reply_time < '2026-12-01'
