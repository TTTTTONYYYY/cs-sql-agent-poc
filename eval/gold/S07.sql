-- 催单后最早一条公开回复；已关闭工单不纳入
WITH ranked AS (
    SELECT
        rem.region,
        (UNIX_TIMESTAMP(r.reply_time) - UNIX_TIMESTAMP(rem.reminder_time)) / 3600.0 AS resp_hours,
        ROW_NUMBER() OVER (PARTITION BY rem.reminder_id ORDER BY r.reply_time ASC) AS rn
    FROM dwd_reminder_record rem
    LEFT JOIN dwd_ticket_reply r
        ON rem.ticket_id = r.ticket_id
       AND r.is_private = 0
       AND r.sender_role IN ('ai_agent', 'human_agent')
       AND r.reply_time >= rem.reminder_time
    WHERE rem.ticket_status <> 'Closed'
      AND rem.reminder_time >= '2026-11-01'
      AND rem.reminder_time < '2026-12-01'
)
SELECT
    region,
    AVG(resp_hours) AS avg_response_hours
FROM ranked
WHERE rn = 1
GROUP BY region
