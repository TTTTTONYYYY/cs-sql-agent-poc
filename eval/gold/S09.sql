-- 上周 = 2026-11-23 <= dt < 2026-11-30；请求量包含空会话
SELECT
    COUNT(*) AS request_cnt
FROM dwd_im_session
WHERE region = 'OVERSEAS'
  AND dt >= '2026-11-23'
  AND dt < '2026-11-30'
