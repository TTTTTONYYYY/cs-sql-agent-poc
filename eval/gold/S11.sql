-- 跨业务域宽表：IM、退货、RMA 先各自按口径聚合，再按区域拼接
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
            / NULLIF(SUM(CASE WHEN audit_time IS NOT NULL AND status IN (2, 3, 4, 5, 6, 7, 8) THEN 1 ELSE 0 END), 0) AS audit_pass_rate
    FROM dwd_return_apply
    WHERE delete_flag = 0
      AND apply_time >= '2026-11-01'
      AND apply_time < '2026-12-01'
    GROUP BY region
),
first_task AS (
    SELECT
        rma_id,
        task_duration_sec,
        ROW_NUMBER() OVER (PARTITION BY rma_id ORDER BY sort ASC) AS rn
    FROM dwd_rma_task
),
rma AS (
    SELECT
        b.region,
        SUM(CASE WHEN b.status = 3 AND (b.total_handle_sec - COALESCE(t.task_duration_sec, 0)) <= 432000 THEN 1 ELSE 0 END) * 1.0
            / NULLIF(COUNT(*), 0) AS rma_5d_net_close_rate
    FROM dwd_rma_base b
    LEFT JOIN first_task t
        ON b.rma_id = t.rma_id AND t.rn = 1
    WHERE b.dt = (SELECT MAX(dt) FROM dwd_rma_base)
      AND b.status NOT IN (1, 5)
      AND b.biz_type = 'return_exchange'
      AND b.submit_time >= '2026-11-01'
      AND b.submit_time < '2026-12-01'
    GROUP BY b.region
),
regions AS (
    SELECT region FROM im
    UNION
    SELECT region FROM ret
    UNION
    SELECT region FROM rma
)
SELECT
    r.region,
    im.im_solve_rate,
    ret.audit_pass_rate,
    rma.rma_5d_net_close_rate
FROM regions r
LEFT JOIN im ON r.region = im.region
LEFT JOIN ret ON r.region = ret.region
LEFT JOIN rma ON r.region = rma.region
