"""Extended fictional SQLite warehouse for the 36-table stress test."""
from eval.sample_db import build_sample_db as build_base_db

STRESS_SCHEMA = """
CREATE TABLE dwd_waybill_track (
    waybill_id TEXT,
    rma_id TEXT,
    apply_id TEXT,
    carrier_code TEXT,
    region TEXT,
    ship_time TEXT,
    sign_time TEXT,
    is_exception INTEGER,
    delete_flag INTEGER
);
CREATE TABLE dwd_waybill_node (
    node_id TEXT,
    waybill_id TEXT,
    node_code TEXT,
    node_time TEXT
);
CREATE TABLE dwd_repair_center_order (
    repair_id TEXT,
    dt TEXT,
    rma_id TEXT,
    site_id TEXT,
    region TEXT,
    fault_category TEXT,
    is_warranty INTEGER,
    repair_status TEXT,
    receive_time TEXT,
    finish_time TEXT,
    labor_cost_usd REAL
);
CREATE TABLE dwd_repair_part_usage (
    usage_id TEXT,
    repair_id TEXT,
    part_sku TEXT,
    part_qty INTEGER,
    unit_cost_usd REAL,
    is_free_warranty INTEGER
);
CREATE TABLE dim_warehouse_site (
    site_id TEXT,
    site_name TEXT,
    region TEXT,
    country_code TEXT,
    site_type TEXT
);
CREATE TABLE dwd_customs_clearance (
    clearance_id TEXT,
    waybill_id TEXT,
    region TEXT,
    hold_time TEXT,
    release_time TEXT,
    duty_usd REAL
);
CREATE TABLE dwd_sales_order (
    order_id TEXT,
    user_id TEXT,
    region TEXT,
    channel TEXT,
    order_time TEXT,
    pay_amount_usd REAL,
    order_status TEXT,
    is_test_order INTEGER
);
CREATE TABLE dwd_order_item (
    order_item_id TEXT,
    order_id TEXT,
    sku_code TEXT,
    product_line TEXT,
    qty INTEGER,
    item_amount_usd REAL
);
CREATE TABLE dwd_device_activation (
    sn_code TEXT,
    dt TEXT,
    order_id TEXT,
    sku_code TEXT,
    region TEXT,
    activate_date TEXT,
    warranty_end_date TEXT,
    is_refurbished INTEGER
);
CREATE TABLE dwd_warranty_claim (
    claim_id TEXT,
    sn_code TEXT,
    rma_id TEXT,
    region TEXT,
    claim_time TEXT,
    approve_time TEXT,
    claim_status TEXT,
    payout_usd REAL
);
CREATE TABLE dim_product_sku (
    sku_code TEXT,
    sku_name TEXT,
    product_line TEXT,
    series TEXT,
    launch_date TEXT
);
CREATE TABLE dwd_refund_ledger (
    ledger_id TEXT,
    order_id TEXT,
    region TEXT,
    refund_source TEXT,
    refund_usd REAL,
    settled_time TEXT,
    is_reversed INTEGER
);
CREATE TABLE dwd_agent_shift (
    shift_id TEXT,
    agent_id TEXT,
    dt TEXT,
    region TEXT,
    team_name TEXT,
    online_sec INTEGER,
    break_sec INTEGER,
    is_training INTEGER
);
CREATE TABLE dwd_qa_inspection (
    qa_id TEXT,
    ticket_id TEXT,
    agent_id TEXT,
    qa_date TEXT,
    qa_score INTEGER,
    has_fatal_error INTEGER,
    is_appealed_overturned INTEGER
);
CREATE TABLE dim_agent_profile (
    agent_id TEXT,
    region TEXT,
    skill_group TEXT,
    hire_date TEXT,
    is_ai_bot INTEGER
);
CREATE TABLE dwd_escalation_log (
    esc_id TEXT,
    ticket_id TEXT,
    region TEXT,
    esc_time TEXT,
    resolve_time TEXT,
    esc_level TEXT,
    is_valid INTEGER
);
CREATE TABLE dwd_csat_survey_raw (
    survey_id TEXT,
    ticket_id TEXT,
    channel TEXT,
    submit_time TEXT,
    score INTEGER,
    is_duplicate INTEGER
);
CREATE TABLE dwd_kb_hit_log (
    hit_id TEXT,
    session_id TEXT,
    doc_id TEXT,
    dt TEXT,
    hit_score REAL,
    is_helpful INTEGER
);
CREATE TABLE ods_return_apply_raw (
    log_id TEXT,
    apply_id TEXT,
    region TEXT,
    raw_status INTEGER,
    op_time TEXT
);
CREATE TABLE ods_im_chat_log_raw (
    msg_id TEXT,
    session_id TEXT,
    dt TEXT,
    msg_text_len INTEGER
);
CREATE TABLE ads_cs_monthly_kpi_bak (
    month_str TEXT,
    region TEXT,
    old_solve_rate REAL
);
CREATE TABLE ads_rma_weekly_report (
    week_start TEXT,
    region TEXT,
    rma_close_rate REAL
);
CREATE TABLE dwd_coupon_issue (
    issue_id TEXT,
    user_id TEXT,
    dt TEXT,
    face_value_usd REAL
);
CREATE TABLE dwd_member_points (
    point_id TEXT,
    user_id TEXT,
    dt TEXT,
    delta_points INTEGER
);
CREATE TABLE dwd_firmware_ota_log (
    ota_id TEXT,
    sn_code TEXT,
    dt TEXT,
    is_success INTEGER
);
CREATE TABLE dwd_community_post (
    post_id TEXT,
    user_id TEXT,
    dt TEXT,
    view_cnt INTEGER
);
CREATE TABLE dwd_b2b_dealer_order (
    dealer_order_id TEXT,
    region TEXT,
    order_time TEXT,
    contract_amount_usd REAL
);
CREATE TABLE dwd_nps_quarterly (
    nps_id TEXT,
    region TEXT,
    quarter TEXT,
    nps_score INTEGER
);
"""


def _insert(conn, table, rows):
    if not rows:
        return
    cols = list(rows[0])
    placeholders = ", ".join("?" for _ in cols)
    sql = f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({placeholders})"
    conn.executemany(sql, [tuple(r[c] for c in cols) for r in rows])


def build_stress_db():
    conn = build_base_db()
    conn.executescript(STRESS_SCHEMA)

    _insert(
        conn,
        "dwd_repair_center_order",
        [
            # Stale snapshot partition (should be ignored when MAX(dt) is used)
            {
                "repair_id": "rep1", "dt": "2026-12-01", "rma_id": "r1", "site_id": "s_us",
                "region": "OVERSEAS", "fault_category": "extruder", "is_warranty": 1,
                "repair_status": "FINISHED", "receive_time": "2026-11-02 00:00:00",
                "finish_time": "2026-11-02 12:00:00", "labor_cost_usd": 30.0,
            },
            # Latest snapshot (2026-12-04)
            {
                "repair_id": "rep1", "dt": "2026-12-04", "rma_id": "r1", "site_id": "s_us",
                "region": "OVERSEAS", "fault_category": "extruder", "is_warranty": 1,
                "repair_status": "FINISHED", "receive_time": "2026-11-02 00:00:00",
                "finish_time": "2026-11-02 06:00:00", "labor_cost_usd": 30.0,
            },
            {
                "repair_id": "rep2", "dt": "2026-12-04", "rma_id": "r2", "site_id": "s_us",
                "region": "OVERSEAS", "fault_category": "bed", "is_warranty": 1,
                "repair_status": "FINISHED", "receive_time": "2026-11-05 00:00:00",
                "finish_time": "2026-11-05 10:00:00", "labor_cost_usd": 20.0,
            },
            {
                "repair_id": "rep3", "dt": "2026-12-04", "rma_id": "r4", "site_id": "s_cn",
                "region": "CN", "fault_category": "board", "is_warranty": 1,
                "repair_status": "FINISHED", "receive_time": "2026-11-06 00:00:00",
                "finish_time": "2026-11-06 04:00:00", "labor_cost_usd": 15.0,
            },
            # Excluded traps: CANCELLED, out-of-warranty, unfinished, October
            {
                "repair_id": "rep4", "dt": "2026-12-04", "rma_id": "r6", "site_id": "s_us",
                "region": "OVERSEAS", "fault_category": "board", "is_warranty": 1,
                "repair_status": "CANCELLED", "receive_time": "2026-11-07 00:00:00",
                "finish_time": "2026-11-07 02:00:00", "labor_cost_usd": 0.0,
            },
            {
                "repair_id": "rep5", "dt": "2026-12-04", "rma_id": "r3", "site_id": "s_cn",
                "region": "CN", "fault_category": "nozzle", "is_warranty": 0,
                "repair_status": "FINISHED", "receive_time": "2026-11-08 00:00:00",
                "finish_time": "2026-11-08 20:00:00", "labor_cost_usd": 50.0,
            },
            {
                "repair_id": "rep6", "dt": "2026-12-04", "rma_id": "r5", "site_id": "s_us",
                "region": "OVERSEAS", "fault_category": "sensor", "is_warranty": 1,
                "repair_status": "REPAIRING", "receive_time": "2026-11-09 00:00:00",
                "finish_time": None, "labor_cost_usd": 0.0,
            },
            {
                "repair_id": "rep7", "dt": "2026-12-04", "rma_id": "r9", "site_id": "s_cn",
                "region": "CN", "fault_category": "motor", "is_warranty": 1,
                "repair_status": "FINISHED", "receive_time": "2026-10-15 00:00:00",
                "finish_time": "2026-10-15 08:00:00", "labor_cost_usd": 10.0,
            },
        ],
    )

    _insert(
        conn,
        "dwd_repair_part_usage",
        [
            {"usage_id": "u1", "repair_id": "rep1", "part_sku": "P_GEAR", "part_qty": 2, "unit_cost_usd": 10.0, "is_free_warranty": 1},
            {"usage_id": "u2", "repair_id": "rep1", "part_sku": "P_HOTEND", "part_qty": 1, "unit_cost_usd": 40.0, "is_free_warranty": 1},
            {"usage_id": "u3", "repair_id": "rep3", "part_sku": "P_BOARD", "part_qty": 1, "unit_cost_usd": 20.0, "is_free_warranty": 1},
            {"usage_id": "u4", "repair_id": "rep5", "part_sku": "P_NOZZLE", "part_qty": 1, "unit_cost_usd": 100.0, "is_free_warranty": 0},
        ],
    )

    _insert(
        conn,
        "dwd_sales_order",
        [
            {"order_id": "ord1", "user_id": "u1", "region": "CN", "channel": "tmall", "order_time": "2026-11-02 10:00:00", "pay_amount_usd": 100.0, "order_status": "PAID", "is_test_order": 0},
            {"order_id": "ord2", "user_id": "u2", "region": "CN", "channel": "web", "order_time": "2026-11-05 11:00:00", "pay_amount_usd": 50.0, "order_status": "SHIPPED", "is_test_order": 0},
            {"order_id": "ord3", "user_id": "u3", "region": "OVERSEAS", "channel": "shopify", "order_time": "2026-11-08 09:00:00", "pay_amount_usd": 300.0, "order_status": "PAID", "is_test_order": 0},
            {"order_id": "ord4", "user_id": "qa_test", "region": "CN", "channel": "web", "order_time": "2026-11-09 09:00:00", "pay_amount_usd": 999.0, "order_status": "PAID", "is_test_order": 1},
            {"order_id": "ord5", "user_id": "u4", "region": "OVERSEAS", "channel": "shopify", "order_time": "2026-11-10 09:00:00", "pay_amount_usd": 200.0, "order_status": "CANCELLED", "is_test_order": 0},
            {"order_id": "ord6", "user_id": "u5", "region": "CN", "channel": "web", "order_time": "2026-11-12 09:00:00", "pay_amount_usd": 80.0, "order_status": "REFUNDED", "is_test_order": 0},
            {"order_id": "ord7", "user_id": "u6", "region": "CN", "channel": "web", "order_time": "2026-10-20 09:00:00", "pay_amount_usd": 500.0, "order_status": "PAID", "is_test_order": 0},
        ],
    )

    _insert(
        conn,
        "dwd_order_item",
        [
            {"order_item_id": "oi1", "order_id": "ord1", "sku_code": "sku_p1", "product_line": "PRINTER", "qty": 1, "item_amount_usd": 60.0},
            {"order_item_id": "oi2", "order_id": "ord1", "sku_code": "sku_f1", "product_line": "FILAMENT", "qty": 2, "item_amount_usd": 40.0},
            {"order_item_id": "oi3", "order_id": "ord2", "sku_code": "sku_f1", "product_line": "FILAMENT", "qty": 2, "item_amount_usd": 50.0},
            {"order_item_id": "oi4", "order_id": "ord3", "sku_code": "sku_p1", "product_line": "PRINTER", "qty": 1, "item_amount_usd": 100.0},
            {"order_item_id": "oi5", "order_id": "ord3", "sku_code": "sku_a1", "product_line": "ACCESSORY", "qty": 2, "item_amount_usd": 100.0},
            {"order_item_id": "oi6", "order_id": "ord3", "sku_code": "sku_f1", "product_line": "FILAMENT", "qty": 4, "item_amount_usd": 100.0},
            {"order_item_id": "oi7", "order_id": "ord4", "sku_code": "sku_p1", "product_line": "PRINTER", "qty": 1, "item_amount_usd": 999.0},
        ],
    )

    _insert(
        conn,
        "dim_product_sku",
        [
            {"sku_code": "sku_p1", "sku_name": "X1C Printer", "product_line": "PRINTER", "series": "X1", "launch_date": "2024-01-01"},
            {"sku_code": "sku_f1", "sku_name": "PLA Basic", "product_line": "FILAMENT", "series": "PLA", "launch_date": "2024-01-01"},
            {"sku_code": "sku_a1", "sku_name": "AMS Hub", "product_line": "ACCESSORY", "series": "AMS", "launch_date": "2024-06-01"},
        ],
    )

    _insert(
        conn,
        "dwd_device_activation",
        [
            # Stale snapshot row to catch missing MAX(dt)
            {"sn_code": "sn1", "dt": "2026-12-01", "order_id": "ord3", "sku_code": "sku_p1", "region": "OVERSEAS", "activate_date": "2026-09-01", "warranty_end_date": "2027-09-01", "is_refurbished": 0},
            # Latest snapshot (2026-12-04)
            {"sn_code": "sn1", "dt": "2026-12-04", "order_id": "ord3", "sku_code": "sku_p1", "region": "OVERSEAS", "activate_date": "2026-09-01", "warranty_end_date": "2027-09-01", "is_refurbished": 0},
            {"sn_code": "sn2", "dt": "2026-12-04", "order_id": "ord3", "sku_code": "sku_p1", "region": "OVERSEAS", "activate_date": "2026-09-02", "warranty_end_date": "2027-09-02", "is_refurbished": 0},
            {"sn_code": "sn3", "dt": "2026-12-04", "order_id": "ord3", "sku_code": "sku_f1", "region": "OVERSEAS", "activate_date": "2026-09-03", "warranty_end_date": "2027-09-03", "is_refurbished": 0},
            {"sn_code": "sn4", "dt": "2026-12-04", "order_id": "ord1", "sku_code": "sku_p1", "region": "CN", "activate_date": "2026-09-04", "warranty_end_date": "2027-09-04", "is_refurbished": 0},
        ],
    )

    _insert(
        conn,
        "dwd_warranty_claim",
        [
            {"claim_id": "c1", "sn_code": "sn1", "rma_id": "r1", "region": "OVERSEAS", "claim_time": "2026-11-05 10:00:00", "approve_time": "2026-11-06 10:00:00", "claim_status": "APPROVED", "payout_usd": 120.0},
            {"claim_id": "c2", "sn_code": "sn2", "rma_id": "r2", "region": "OVERSEAS", "claim_time": "2026-11-06 10:00:00", "approve_time": None, "claim_status": "REJECTED", "payout_usd": 0.0},
            {"claim_id": "c3", "sn_code": "sn1", "rma_id": "r1", "region": "OVERSEAS", "claim_time": "2026-11-07 10:00:00", "approve_time": None, "claim_status": "VOID", "payout_usd": 999.0},
            {"claim_id": "c4", "sn_code": "sn3", "rma_id": "r3", "region": "OVERSEAS", "claim_time": "2026-11-08 10:00:00", "approve_time": "2026-11-08 12:00:00", "claim_status": "APPROVED", "payout_usd": 30.0},
            {"claim_id": "c5", "sn_code": "sn4", "rma_id": "r4", "region": "CN", "claim_time": "2026-11-09 10:00:00", "approve_time": "2026-11-09 12:00:00", "claim_status": "APPROVED", "payout_usd": 200.0},
            {"claim_id": "c6", "sn_code": "sn2", "rma_id": "r2", "region": "OVERSEAS", "claim_time": "2026-10-10 10:00:00", "approve_time": "2026-10-10 12:00:00", "claim_status": "APPROVED", "payout_usd": 150.0},
        ],
    )

    _insert(
        conn,
        "dwd_waybill_track",
        [
            {"waybill_id": "wb1", "rma_id": "r1", "apply_id": "a6", "carrier_code": "DHL", "region": "OVERSEAS", "ship_time": "2026-11-01 00:00:00", "sign_time": "2026-11-02 00:00:00", "is_exception": 0, "delete_flag": 0},
            {"waybill_id": "wb2", "rma_id": "r2", "apply_id": "a6", "carrier_code": "DHL", "region": "OVERSEAS", "ship_time": "2026-11-03 00:00:00", "sign_time": "2026-11-04 12:00:00", "is_exception": 0, "delete_flag": 0},
            {"waybill_id": "wb3", "rma_id": "r4", "apply_id": "a1", "carrier_code": "SF", "region": "CN", "ship_time": "2026-11-05 00:00:00", "sign_time": "2026-11-05 12:00:00", "is_exception": 0, "delete_flag": 0},
            {"waybill_id": "wb4", "rma_id": "r3", "apply_id": "a3", "carrier_code": "DHL", "region": "OVERSEAS", "ship_time": "2026-11-06 00:00:00", "sign_time": "2026-11-10 00:00:00", "is_exception": 1, "delete_flag": 0},
            {"waybill_id": "wb5", "rma_id": "r5", "apply_id": "a4", "carrier_code": "DHL", "region": "OVERSEAS", "ship_time": "2026-11-07 00:00:00", "sign_time": "2026-11-08 00:00:00", "is_exception": 0, "delete_flag": 1},
            {"waybill_id": "wb6", "rma_id": "r6", "apply_id": "a2", "carrier_code": "SF", "region": "CN", "ship_time": "2026-11-08 00:00:00", "sign_time": None, "is_exception": 0, "delete_flag": 0},
            {"waybill_id": "wb7", "rma_id": "r1", "apply_id": "a8", "carrier_code": "UPS", "region": "OVERSEAS", "ship_time": "2026-10-12 00:00:00", "sign_time": "2026-10-13 00:00:00", "is_exception": 0, "delete_flag": 0},
        ],
    )

    _insert(
        conn,
        "dwd_waybill_node",
        [
            {"node_id": "n1", "waybill_id": "wb1", "node_code": "PICKUP", "node_time": "2026-11-01 00:00:00"},
            {"node_id": "n2", "waybill_id": "wb1", "node_code": "CUSTOMS", "node_time": "2026-11-01 12:00:00"},
            {"node_id": "n3", "waybill_id": "wb1", "node_code": "DELIVERED", "node_time": "2026-11-02 00:00:00"},
        ],
    )

    _insert(
        conn,
        "dim_agent_profile",
        [
            {"agent_id": "ag1", "region": "CN", "skill_group": "售后专家", "hire_date": "2024-03-01", "is_ai_bot": 0},
            {"agent_id": "ag2", "region": "OVERSEAS", "skill_group": "英语技术", "hire_date": "2024-05-01", "is_ai_bot": 0},
            {"agent_id": "ag_bot", "region": "CN", "skill_group": "AI", "hire_date": "2025-01-01", "is_ai_bot": 1},
        ],
    )

    _insert(
        conn,
        "dwd_qa_inspection",
        [
            {"qa_id": "q1", "ticket_id": "t1", "agent_id": "ag1", "qa_date": "2026-11-05", "qa_score": 90, "has_fatal_error": 0, "is_appealed_overturned": 0},
            {"qa_id": "q2", "ticket_id": "t2", "agent_id": "ag1", "qa_date": "2026-11-06", "qa_score": 60, "has_fatal_error": 1, "is_appealed_overturned": 0},
            {"qa_id": "q3", "ticket_id": "t9", "agent_id": "ag2", "qa_date": "2026-11-07", "qa_score": 88, "has_fatal_error": 0, "is_appealed_overturned": 0},
            {"qa_id": "q4", "ticket_id": "t3", "agent_id": "ag1", "qa_date": "2026-11-08", "qa_score": 50, "has_fatal_error": 1, "is_appealed_overturned": 1},
            {"qa_id": "q5", "ticket_id": "t1", "agent_id": "ag_bot", "qa_date": "2026-11-09", "qa_score": 100, "has_fatal_error": 0, "is_appealed_overturned": 0},
            {"qa_id": "q6", "ticket_id": "t6", "agent_id": "ag1", "qa_date": "2026-10-25", "qa_score": 70, "has_fatal_error": 0, "is_appealed_overturned": 0},
        ],
    )

    _insert(
        conn,
        "dwd_agent_shift",
        [
            {"shift_id": "sh1", "agent_id": "ag1", "dt": "2026-11-05", "region": "CN", "team_name": "国内一组", "online_sec": 28800, "break_sec": 3600, "is_training": 0},
            {"shift_id": "sh2", "agent_id": "ag1", "dt": "2026-11-06", "region": "CN", "team_name": "国内一组", "online_sec": 14400, "break_sec": 0, "is_training": 0},
            {"shift_id": "sh3", "agent_id": "ag2", "dt": "2026-11-07", "region": "OVERSEAS", "team_name": "海外技术组", "online_sec": 28800, "break_sec": 7200, "is_training": 0},
            {"shift_id": "sh4", "agent_id": "ag1", "dt": "2026-11-08", "region": "CN", "team_name": "新人培训", "online_sec": 28800, "break_sec": 14400, "is_training": 1},
            {"shift_id": "sh5", "agent_id": "ag1", "dt": "2026-10-28", "region": "CN", "team_name": "国内一组", "online_sec": 28800, "break_sec": 1800, "is_training": 0},
        ],
    )

    _insert(
        conn,
        "dwd_refund_ledger",
        [
            {"ledger_id": "l1", "order_id": "ord1", "region": "CN", "refund_source": "RETURN", "refund_usd": 100.0, "settled_time": "2026-11-03 00:00:00", "is_reversed": 0},
            {"ledger_id": "l2", "order_id": "ord2", "region": "CN", "refund_source": "GOODWILL", "refund_usd": 25.0, "settled_time": "2026-11-04 00:00:00", "is_reversed": 0},
            {"ledger_id": "l3", "order_id": "ord3", "region": "OVERSEAS", "refund_source": "RETURN", "refund_usd": 200.0, "settled_time": "2026-11-05 00:00:00", "is_reversed": 0},
            {"ledger_id": "l4", "order_id": "ord3", "region": "OVERSEAS", "refund_source": "GOODWILL", "refund_usd": 40.0, "settled_time": "2026-11-06 00:00:00", "is_reversed": 0},
            {"ledger_id": "l5", "order_id": "ord1", "region": "CN", "refund_source": "PRICE_ADJ", "refund_usd": 80.0, "settled_time": "2026-11-07 00:00:00", "is_reversed": 0},
            {"ledger_id": "l6", "order_id": "ord2", "region": "CN", "refund_source": "RETURN", "refund_usd": 999.0, "settled_time": "2026-11-08 00:00:00", "is_reversed": 1},
            {"ledger_id": "l7", "order_id": "ord3", "region": "OVERSEAS", "refund_source": "RETURN", "refund_usd": 500.0, "settled_time": "2026-10-20 00:00:00", "is_reversed": 0},
        ],
    )

    # Distractor table rows with deliberately wrong numbers
    _insert(
        conn,
        "dwd_b2b_dealer_order",
        [
            {"dealer_order_id": "d1", "region": "CN", "order_time": "2026-11-01 00:00:00", "contract_amount_usd": 50000.0}
        ],
    )
    _insert(
        conn,
        "ads_cs_monthly_kpi_bak",
        [{"month_str": "2026-11", "region": "CN", "old_solve_rate": 0.11}],
    )
    conn.commit()
    return conn
