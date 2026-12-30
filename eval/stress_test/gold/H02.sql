-- H02: 先按 order_id 预聚合 1:N 商品明细，再 LEFT JOIN 订单主表防主表订单数与实付额膨胀
WITH item_agg AS (
    SELECT
        order_id,
        SUM(item_amount_usd) AS items_amount_usd
    FROM dwd_order_item
    GROUP BY order_id
)
SELECT
    o.region,
    COUNT(*) AS order_cnt,
    SUM(o.pay_amount_usd) AS total_pay_usd,
    SUM(COALESCE(i.items_amount_usd, 0)) AS total_items_usd
FROM dwd_sales_order o
LEFT JOIN item_agg i
    ON o.order_id = i.order_id
WHERE o.is_test_order = 0
  AND o.order_status IN ('PAID', 'SHIPPED')
  AND o.order_time >= '2026-11-01'
  AND o.order_time < '2026-12-01'
GROUP BY o.region
