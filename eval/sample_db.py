"""Fictional local warehouse used only to grade generated SQL. No real business data."""
import sqlite3

SCHEMA = """
CREATE TABLE dwd_im_session (
    session_id TEXT,
    dt TEXT,
    region TEXT,
    channel_code TEXT,
    user_msg_cnt INTEGER,
    ai_msg_cnt INTEGER,
    is_transfer_human INTEGER,
    transfer_type TEXT,
    rating TEXT
);
CREATE TABLE dwd_ticket_base (
    ticket_id TEXT,
    dt TEXT,
    region TEXT,
    subject TEXT,
    create_role TEXT,
    scenario TEXT,
    ai_status TEXT,
    handoff_reason TEXT,
    csat_score INTEGER,
    eval_date TEXT
);
CREATE TABLE dwd_ticket_reply (
    reply_id TEXT,
    ticket_id TEXT,
    reply_time TEXT,
    sender_role TEXT,
    is_private INTEGER
);
CREATE TABLE dwd_return_apply (
    apply_id TEXT,
    region TEXT,
    status INTEGER,
    apply_time TEXT,
    audit_time TEXT,
    return_ship_time TEXT,
    delivery_time TEXT,
    acceptance_time TEXT,
    delete_flag INTEGER
);
CREATE TABLE dwd_return_order (
    return_order_id TEXT,
    apply_id TEXT,
    created_at TEXT,
    refund_amount REAL,
    refund_time TEXT,
    refund_failed INTEGER
);
CREATE TABLE dwd_rma_base (
    rma_id TEXT,
    dt TEXT,
    region TEXT,
    biz_type TEXT,
    status INTEGER,
    submit_time TEXT,
    first_response_time TEXT,
    total_handle_sec INTEGER,
    complete_time TEXT
);
CREATE TABLE dwd_rma_task (
    task_id TEXT,
    rma_id TEXT,
    sort INTEGER,
    task_start_time TEXT,
    task_end_time TEXT,
    task_duration_sec INTEGER
);
CREATE TABLE dwd_reminder_record (
    reminder_id TEXT,
    ticket_id TEXT,
    region TEXT,
    ticket_status TEXT,
    reminder_time TEXT
);
"""


def build_sample_db():
    """Create an in-memory SQLite database with a small fictional snapshot."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    _insert(conn, "dwd_im_session", _im_rows())
    _insert(conn, "dwd_ticket_base", _ticket_rows())
    _insert(conn, "dwd_ticket_reply", _reply_rows())
    _insert(conn, "dwd_return_apply", _apply_rows())
    _insert(conn, "dwd_return_order", _order_rows())
    _insert(conn, "dwd_rma_base", _rma_rows())
    _insert(conn, "dwd_rma_task", _task_rows())
    _insert(conn, "dwd_reminder_record", _reminder_rows())
    conn.commit()
    return conn


def _insert(conn, table, rows):
    if not rows:
        return
    columns = list(rows[0])
    placeholders = ", ".join("?" for _ in columns)
    sql = f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({placeholders})"
    conn.executemany(sql, [tuple(row[col] for col in columns) for row in rows])


def _im_rows():
    def row(sid, dt, region, channel, user_cnt, ai_cnt, transfer, transfer_type, rating):
        return {
            "session_id": sid,
            "dt": dt,
            "region": region,
            "channel_code": channel,
            "user_msg_cnt": user_cnt,
            "ai_msg_cnt": ai_cnt,
            "is_transfer_human": transfer,
            "transfer_type": transfer_type,
            "rating": rating,
        }

    return [
        row("cn1", "2026-11-05", "CN", "app", 2, 2, 0, "none", "like"),
        row("cn2", "2026-11-06", "CN", "web", 1, 1, 0, "none", None),
        row("cn3", "2026-11-07", "CN", "app", 4, 3, 1, "user_manual", "dislike"),
        row("cn4", "2026-11-08", "CN", "app", 0, 0, 0, "none", None),
        row("os1", "2026-11-05", "OVERSEAS", "web", 2, 2, 0, "none", "like"),
        row("os2", "2026-11-06", "OVERSEAS", "app", 3, 1, 1, "ai_active", None),
        row("os3", "2026-11-07", "OVERSEAS", "web", 0, 1, 0, "none", None),
        row("osw1", "2026-11-24", "OVERSEAS", "app", 1, 1, 0, "none", None),
        row("osw2", "2026-11-25", "OVERSEAS", "app", 0, 0, 0, "none", None),
        row("osw3", "2026-11-26", "OVERSEAS", "web", 2, 1, 1, "user_manual", None),
        row("osd1", "2026-12-03", "OVERSEAS", "app", 1, 1, 0, "none", None),
        row("osd2", "2026-12-03", "OVERSEAS", "app", 1, 1, 0, "none", None),
        row("osd3", "2026-12-04", "OVERSEAS", "web", 2, 1, 1, "ai_active", None),
        row("osd4", "2026-12-04", "OVERSEAS", "web", 1, 1, 0, "none", None),
        row("cnoct", "2026-10-10", "CN", "app", 5, 1, 1, "ai_active", None),
    ]


def _ticket_rows():
    def row(tid, dt, region, subject, role, scenario, status, reason, score, eval_date):
        return {
            "ticket_id": tid,
            "dt": dt,
            "region": region,
            "subject": subject,
            "create_role": role,
            "scenario": scenario,
            "ai_status": status,
            "handoff_reason": reason,
            "csat_score": score,
            "eval_date": eval_date,
        }

    return [
        row("t1", "2026-11-02", "CN", "GENERAL", "user", "after_order", "AI_SOLVED", None, 5, "2026-11-03"),
        row("t2", "2026-11-04", "CN", "TECH", "user", "tech_help", "AI_HANDOFF", "ai_unable", None, None),
        row("t3", "2026-11-05", "CN", "GENERAL", "user", "after_order", "NO_AI", None, None, None),
        row("t4", "2026-11-06", "CN", "GENERAL", "user", "bad_review", "AI_SOLVED", None, 5, "2026-11-07"),
        row("t5", "2026-11-08", "CN", "GENERAL", "agent", "after_order", "AI_SOLVED", None, 5, "2026-11-09"),
        row("t6", "2026-10-20", "CN", "GENERAL", "user", "after_order", "AI_SOLVED", None, 5, "2026-11-15"),
        row("t7", "2026-11-18", "CN", "GENERAL", "user", "after_order", "AI_SOLVED", None, 2, "2026-12-02"),
        row("t8", "2026-11-12", "CN", "GENERAL", "user", "after_order", "AI_SOLVED", None, 4, "2026-11-20"),
        row("t9", "2026-11-03", "OVERSEAS", "GENERAL", "user", "after_order", "AI_SOLVED", None, 4, "2026-11-11"),
        row("t10", "2026-11-04", "OVERSEAS", "TECH", "user", "tech_help", "AI_ROUTED", None, None, None),
    ]


def _reply_rows():
    def row(rid, tid, at, role, private):
        return {
            "reply_id": rid,
            "ticket_id": tid,
            "reply_time": at,
            "sender_role": role,
            "is_private": private,
        }

    return [
        row("r1", "tk1", "2026-11-10 03:00:00", "ai_agent", 0),
        row("r2", "tk1", "2026-11-10 05:00:00", "human_agent", 0),
        row("r3", "tk2", "2026-11-11 01:00:00", "ai_agent", 0),
        row("r4", "tk2", "2026-11-12 02:00:00", "human_agent", 0),
        row("r5", "tk1", "2026-11-10 01:00:00", "ai_agent", 1),
        row("r6", "tk1", "2026-11-10 08:00:00", "system_bot", 0),
        row("r7", "tk1", "2026-10-01 00:00:00", "ai_agent", 0),
        row("r8", "tk1", "2026-11-20 00:00:00", "human_agent", 0),
    ]


def _apply_rows():
    def row(aid, region, status, apply_time, audit_time, delete_flag):
        return {
            "apply_id": aid,
            "region": region,
            "status": status,
            "apply_time": apply_time,
            "audit_time": audit_time,
            "return_ship_time": None,
            "delivery_time": None,
            "acceptance_time": None,
            "delete_flag": delete_flag,
        }

    return [
        row("a1", "CN", 2, "2026-11-01 00:00:00", "2026-11-01 02:00:00", 0),
        row("a2", "CN", 3, "2026-11-02 00:00:00", "2026-11-02 10:00:00", 0),
        row("a3", "CN", 4, "2026-11-03 00:00:00", "2026-11-03 04:00:00", 0),
        row("a4", "CN", 8, "2026-11-04 00:00:00", "2026-11-06 00:00:00", 1),
        row("a5", "CN", 1, "2026-11-05 00:00:00", None, 0),
        row("a6", "OVERSEAS", 8, "2026-11-06 00:00:00", "2026-11-06 08:00:00", 0),
        row("a7", "OVERSEAS", 3, "2026-11-07 00:00:00", "2026-11-07 01:00:00", 0),
        row("a8", "CN", 2, "2026-10-01 00:00:00", "2026-10-01 20:00:00", 0),
    ]


def _order_rows():
    def row(oid, aid, created, amount, refund_time, failed):
        return {
            "return_order_id": oid,
            "apply_id": aid,
            "created_at": created,
            "refund_amount": amount,
            "refund_time": refund_time,
            "refund_failed": failed,
        }

    return [
        row("o1", "a1", "2026-11-01 12:00:00", 999, "2026-11-02 00:00:00", 0),
        row("o2", "a1", "2026-11-08 12:00:00", 50, "2026-11-09 00:00:00", 0),
        row("o3", "a3", "2026-11-04 00:00:00", 20, "2026-11-10 00:00:00", 0),
        row("o4", "a6", "2026-11-07 00:00:00", 30, None, 0),
        row("o5", "a6", "2026-11-09 00:00:00", 7, "2026-11-12 00:00:00", 1),
    ]


def _rma_rows():
    def row(rid, dt, region, biz, status, submit, total, complete, first_resp=None):
        return {
            "rma_id": rid,
            "dt": dt,
            "region": region,
            "biz_type": biz,
            "status": status,
            "submit_time": submit,
            "first_response_time": first_resp,
            "total_handle_sec": total,
            "complete_time": complete,
        }

    return [
        row("r1", "2026-12-01", "OVERSEAS", "return_exchange", 3, "2026-11-02 00:00:00", 100000, "2026-11-08 00:00:00", "2026-11-02 06:00:00"),
        row("r1", "2026-12-04", "OVERSEAS", "return_exchange", 3, "2026-11-02 00:00:00", 500000, "2026-11-10 00:00:00", "2026-11-02 06:00:00"),
        row("r2", "2026-12-04", "OVERSEAS", "return_exchange", 2, "2026-11-05 00:00:00", None, None, None),
        row("r3", "2026-12-04", "OVERSEAS", "reship", 3, "2026-11-06 00:00:00", 10000, "2026-11-07 00:00:00", "2026-11-06 20:00:00"),
        row("r4", "2026-12-04", "CN", "return_exchange", 3, "2026-11-06 00:00:00", 10000, "2026-11-07 00:00:00", "2026-11-06 04:00:00"),
        row("r5", "2026-12-04", "OVERSEAS", "return_exchange", 1, "2026-11-07 00:00:00", None, None, None),
        row("r6", "2026-12-04", "OVERSEAS", "return_exchange", 5, "2026-11-08 00:00:00", 10, None, None),
    ]


def _task_rows():
    def row(tid, rid, sort, duration):
        return {
            "task_id": tid,
            "rma_id": rid,
            "sort": sort,
            "task_start_time": None,
            "task_end_time": None,
            "task_duration_sec": duration,
        }

    return [
        row("k1", "r1", 1, 80000),
        row("k2", "r1", 2, 5000),
        row("k3", "r2", 1, 1000),
        row("k4", "r4", 1, 1000),
    ]


def _reminder_rows():
    def row(rid, tid, region, status, at):
        return {
            "reminder_id": rid,
            "ticket_id": tid,
            "region": region,
            "ticket_status": status,
            "reminder_time": at,
        }

    return [
        row("rem1", "tk1", "CN", "Open", "2026-11-10 00:00:00"),
        row("rem2", "tk9", "CN", "Open", "2026-11-15 00:00:00"),
        row("rem3", "tk1", "CN", "Closed", "2026-11-16 00:00:00"),
        row("rem4", "tk2", "OVERSEAS", "Open", "2026-11-11 00:00:00"),
    ]
