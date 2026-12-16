-- 同名「解决率」必须分别使用 IM 有效会话口径和工单 AI 分流口径
WITH im AS (
    SELECT
        region,
        SUM(CASE WHEN user_msg_cnt > 0 AND is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0
            / NULLIF(SUM(CASE WHEN user_msg_cnt > 0 THEN 1 ELSE 0 END), 0) AS im_solve_rate
    FROM dwd_im_session
    WHERE dt >= '2026-11-01'
      AND dt < '2026-12-01'
    GROUP BY region
),
tk AS (
    SELECT
        region,
        SUM(CASE WHEN ai_status = 'AI_SOLVED' THEN 1 ELSE 0 END) * 1.0
            / NULLIF(SUM(CASE WHEN ai_status IN ('AI_ROUTED', 'AI_HANDOFF', 'AI_SOLVED') THEN 1 ELSE 0 END), 0) AS ticket_ai_solve_rate
    FROM dwd_ticket_base
    WHERE create_role = 'user'
      AND scenario <> 'bad_review'
      AND dt >= '2026-11-01'
      AND dt < '2026-12-01'
    GROUP BY region
)
SELECT
    im.region,
    im.im_solve_rate,
    tk.ticket_ai_solve_rate
FROM im
JOIN tk ON im.region = tk.region
