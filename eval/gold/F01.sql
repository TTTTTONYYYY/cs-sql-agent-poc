-- 追问只看海外：保留有效会话分母与上个月时间范围
SELECT
    region,
    SUM(CASE WHEN user_msg_cnt > 0 AND is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN user_msg_cnt > 0 THEN 1 ELSE 0 END), 0) AS im_solve_rate
FROM dwd_im_session
WHERE dt >= '2026-11-01'
  AND dt < '2026-12-01'
  AND region = 'OVERSEAS'
GROUP BY region
