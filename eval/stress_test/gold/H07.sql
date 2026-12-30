-- H07: 4 个业务域 5 张表跨界大盘，先各自按口径聚合再按区域拼接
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
ret AS (
    SELECT
        region,
        SUM(CASE WHEN audit_time IS NOT NULL AND status <> 3 THEN 1 ELSE 0 END) * 1.0
            / NULLIF(SUM(CASE WHEN audit_time IS NOT NULL AND status IN (2, 3, 4, 5, 6, 7, 8) THEN 1 ELSE 0 END), 0) AS return_audit_pass_rate
    FROM dwd_return_apply
    WHERE delete_flag = 0
      AND apply_time >= '2026-11-01'
      AND apply_time < '2026-12-01'
    GROUP BY region
),
rep AS (
    SELECT
        region,
        AVG((UNIX_TIMESTAMP(finish_time) - UNIX_TIMESTAMP(receive_time)) / 3600.0) AS avg_repair_hours
    FROM dwd_repair_center_order
    WHERE dt = (SELECT MAX(dt) FROM dwd_repair_center_order)
      AND repair_status NOT IN ('CANCELLED')
      AND repair_status = 'FINISHED'
      AND is_warranty = 1
      AND receive_time IS NOT NULL
      AND finish_time IS NOT NULL
      AND receive_time >= '2026-11-01'
      AND receive_time < '2026-12-01'
    GROUP BY region
),
qa AS (
    SELECT
        p.region,
        AVG(q.qa_score * 1.0) AS qa_human_avg_score
    FROM dwd_qa_inspection q
    JOIN dim_agent_profile p
        ON q.agent_id = p.agent_id
    WHERE q.is_appealed_overturned = 0
      AND p.is_ai_bot = 0
      AND q.qa_date >= '2026-11-01'
      AND q.qa_date < '2026-12-01'
    GROUP BY p.region
),
regions AS (
    SELECT region FROM im
    UNION
    SELECT region FROM ret
    UNION
    SELECT region FROM rep
    UNION
    SELECT region FROM qa
)
SELECT
    r.region,
    im.im_solve_rate,
    ret.return_audit_pass_rate,
    rep.avg_repair_hours,
    qa.qa_human_avg_score
FROM regions r
LEFT JOIN im ON r.region = im.region
LEFT JOIN ret ON r.region = ret.region
LEFT JOIN rep ON r.region = rep.region
LEFT JOIN qa ON r.region = qa.region
