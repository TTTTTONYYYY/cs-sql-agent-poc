-- 最新快照分区用 MAX(dt)，首任务按 sort 取第一条
WITH first_task AS (
    SELECT
        rma_id,
        task_duration_sec,
        ROW_NUMBER() OVER (PARTITION BY rma_id ORDER BY sort ASC) AS rn
    FROM dwd_rma_task
)
SELECT
    b.rma_id,
    b.total_handle_sec,
    t.task_duration_sec AS first_task_sec,
    CASE
        WHEN b.status = 3 AND (b.total_handle_sec - COALESCE(t.task_duration_sec, 0)) <= 432000 THEN 1
        ELSE 0
    END AS is_5d_net_closed
FROM dwd_rma_base b
LEFT JOIN first_task t
    ON b.rma_id = t.rma_id AND t.rn = 1
WHERE b.dt = (SELECT MAX(dt) FROM dwd_rma_base)
  AND b.status NOT IN (1, 5)
  AND b.region = 'OVERSEAS'
  AND b.biz_type = 'return_exchange'
  AND b.submit_time >= '2026-11-01'
  AND b.submit_time < '2026-12-01'
