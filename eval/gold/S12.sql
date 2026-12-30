-- 口语化需求映射为智能 IM 解决率，按区域与渠道拆解，分母仅计有效对话
SELECT
    region,
    channel_code,
    SUM(CASE WHEN user_msg_cnt > 0 AND is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN user_msg_cnt > 0 THEN 1 ELSE 0 END), 0) AS im_solve_rate
FROM dwd_im_session
WHERE dt >= '2026-11-01'
  AND dt < '2026-12-01'
GROUP BY region, channel_code
