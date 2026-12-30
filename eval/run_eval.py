"""Offline self-check and live model evaluation for the SQL assistant."""
import argparse
import json
import os
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.grader import compare_queries, execute_query  # noqa: E402
from eval.sample_db import build_sample_db  # noqa: E402
from sql_assistant.dates import previous_month, previous_week  # noqa: E402
from sql_assistant.generator import UnsupportedRequest, generate_sql  # noqa: E402
from sql_assistant.graph import invoke_sql_graph  # noqa: E402
from sql_assistant.llm import load_dotenv  # noqa: E402
from sql_assistant.loader import build_system_prompt, load_bundle  # noqa: E402
from sql_assistant.manage_meta import add_join, add_table, upsert_column, upsert_metric  # noqa: E402
from sql_assistant.redline_checker import check_sql_redlines  # noqa: E402
from sql_assistant.sql_scan import mask_strings, referenced_sources, strip_comments  # noqa: E402

CASES_PATH = Path(__file__).with_name("test_cases.json")
GOLD_DIR = Path(__file__).with_name("gold")
RESULTS_DIR = Path(__file__).with_name("results")


class UnnecessaryClarification(Exception):
    """A SQL case asked a clarifying question instead of producing SQL."""

    def __init__(self, question):
        self.question = question
        super().__init__(question)


def load_suite():
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


def load_gold(case_id):
    path = GOLD_DIR / f"{case_id}.sql"
    if not path.is_file():
        raise FileNotFoundError(f"缺少标准 SQL：{path}")
    return path.read_text(encoding="utf-8")


def check_metadata_and_prompt():
    """Verify metadata completeness, cross-references, and prompt assembly."""
    bundle = load_bundle()
    tables = bundle["tables"]
    joins = bundle["joins"]
    metrics = bundle["metrics"]
    examples = bundle["examples"]

    assert len(tables) == 8, f"预期 8 张表，实际 {len(tables)}"
    assert len(joins) == 4, f"预期 4 组关联，实际 {len(joins)}"
    assert len(metrics) == 14, f"预期 14 个指标，实际 {len(metrics)}"
    assert len(examples) == 3, f"预期 3 条范例，实际 {len(examples)}"

    for table_name, info in tables.items():
        for req in ("domain", "business_meaning", "grain", "refresh_mode", "updated_at", "columns"):
            assert info.get(req), f"表 {table_name} 缺少必填元信息 {req}"

    for item in joins:
        assert item["left_table"] in tables and item["right_table"] in tables, f"关联 {item['id']} 引用了未定义表"

    for metric in metrics:
        for dep in metric["dependent_tables"]:
            assert dep in tables, f"指标 {metric['id']} 引用了未定义表 {dep}"
        assert metric.get("updated_at"), f"指标 {metric['id']} 缺少 updated_at"

    anchor = date(2026, 12, 6)
    prompt_text = build_system_prompt(today=anchor, bundle=bundle)
    month_start, month_end = previous_month(anchor)
    week_start, week_end = previous_week(anchor)
    assert "六条绝对红线" in prompt_text and "dwd_return_apply" in prompt_text
    assert month_start.isoformat() in prompt_text and week_start.isoformat() in prompt_text
    assert "MAX(dt)" in prompt_text
    assert month_end == date(2026, 12, 1) and week_end == date(2026, 11, 30)
    print("[PASS] 元数据与提示词契约校验：8 张表、4 组血缘、14 个指标、3 条范例全部引用自洽")


def check_redlines():
    """Adversarial misses must be caught, and the three canonical examples must stay clean."""
    bundle = load_bundle()
    joins = bundle["joins"]
    tables = bundle["tables"]

    negative_cases = [
        ("拦截删库 DELETE", "DELETE FROM dwd_return_apply WHERE delete_flag = 0"),
        ("拦截非 SELECT 更新", "UPDATE dwd_im_session SET user_msg_cnt = 1"),
        (
            "拦截耗时空值填 0",
            "SELECT AVG(COALESCE(audit_time, 0)) FROM dwd_return_apply WHERE delete_flag = 0",
        ),
        (
            "拦截 1:N 裸 JOIN",
            "SELECT a.apply_id, o.refund_amount FROM dwd_return_apply a "
            "LEFT JOIN dwd_return_order o ON a.apply_id = o.apply_id WHERE a.delete_flag = 0 "
            "AND o.refund_failed = 0 AND o.refund_time IS NOT NULL",
        ),
        (
            "拦截漏加软删除 delete_flag",
            "SELECT COUNT(*) FROM dwd_return_apply WHERE apply_time >= '2026-11-01'",
        ),
        (
            "拦截条件值写反 delete_flag = 1",
            "SELECT COUNT(*) FROM dwd_return_apply WHERE delete_flag = 1",
        ),
        (
            "拦截漏加内部备注 is_private",
            "SELECT COUNT(*) FROM dwd_ticket_reply WHERE sender_role = 'ai_agent'",
        ),
        (
            "拦截 is_private 条件值写反",
            "SELECT COUNT(*) FROM dwd_ticket_reply WHERE is_private = 1",
        ),
        (
            "拦截漏加 RMA status 排除",
            "SELECT COUNT(*) FROM dwd_rma_base WHERE region = 'OVERSEAS'",
        ),
        (
            "拦截快照分区写死日期",
            "SELECT COUNT(*) FROM dwd_rma_base WHERE dt = '2026-12-05' AND status NOT IN (1, 5)",
        ),
        (
            "拦截动态分母缺 NULLIF",
            "SELECT SUM(is_transfer_human) * 1.0 / COUNT(*) FROM dwd_im_session WHERE user_msg_cnt > 0",
        ),
        (
            "拦截 DISTINCT 冒充 1:N 去重",
            "SELECT DISTINCT a.apply_id, o.refund_amount FROM dwd_return_apply a "
            "JOIN dwd_return_order o ON a.apply_id = o.apply_id "
            "WHERE a.delete_flag = 0 AND o.refund_failed = 0 AND o.refund_time IS NOT NULL",
        ),
        (
            "拦截 GROUP BY + MAX 冒充退货订单去重",
            "SELECT a.apply_id, MAX(o.refund_amount) AS refund_amount FROM dwd_return_apply a "
            "JOIN dwd_return_order o ON a.apply_id = o.apply_id "
            "WHERE a.delete_flag = 0 AND o.refund_failed = 0 AND o.refund_time IS NOT NULL "
            "GROUP BY a.apply_id",
        ),
        (
            "拦截耗时 IFNULL 空值填 0",
            "SELECT AVG(IFNULL(audit_time, 0)) FROM dwd_return_apply WHERE delete_flag = 0",
        ),
        (
            "拦截耗时 NVL 空值填 0",
            "SELECT AVG(NVL(audit_time, 0)) FROM dwd_return_apply WHERE delete_flag = 0",
        ),
        (
            "拦截多语句注入分号拼接",
            "SELECT COUNT(*) FROM dwd_return_apply WHERE delete_flag = 0; DROP TABLE dwd_return_apply",
        ),
        (
            "拦截不存在的字段",
            "SELECT not_a_real_column FROM dwd_return_apply WHERE delete_flag = 0",
        ),
        (
            "拦截不存在的表",
            "SELECT id FROM dwd_not_exist",
        ),
    ]
    for label, bad_sql in negative_cases:
        violations, _ = check_sql_redlines(bad_sql, joins=joins, tables=tables)
        assert violations, f"红线质检器未拦截：{label}\nSQL: {bad_sql}"

    equivalent_clean_cases = [
        (
            "等价谓词 0 = delete_flag",
            "SELECT COUNT(*) AS cnt FROM dwd_return_apply WHERE 0 = delete_flag",
        ),
        (
            "等价谓词 NOT (status IN (1, 5))",
            "SELECT COUNT(*) AS cnt FROM dwd_rma_base WHERE dt = (SELECT MAX(dt) FROM dwd_rma_base) AND NOT (status IN (1, 5))",
        ),
        (
            "等价谓词 status <> 1 AND status != 5",
            "SELECT COUNT(*) AS cnt FROM dwd_rma_base WHERE dt = (SELECT MAX(dt) FROM dwd_rma_base) AND status <> 1 AND status != 5",
        ),
    ]
    for label, ok_sql in equivalent_clean_cases:
        violations, _ = check_sql_redlines(ok_sql, joins=joins, tables=tables)
        assert not violations, f"等价合法谓词被误报：{label} -> {violations}"

    for idx, example in enumerate(bundle["examples"], 1):
        violations, _ = check_sql_redlines(example["sql"], joins=joins, tables=tables)
        assert not violations, f"标准范例 {idx} ({example['title']}) 误报违规：{violations}"

    preagg = """
        WITH reply_agg AS (
            SELECT ticket_id, COUNT(*) AS cnt
            FROM dwd_ticket_reply
            WHERE is_private = 0
            GROUP BY ticket_id
        )
        SELECT b.ticket_id, r.cnt
        FROM dwd_ticket_base b
        LEFT JOIN reply_agg r ON b.ticket_id = r.ticket_id
        WHERE b.create_role = 'user'
          AND b.scenario <> 'bad_review'
          AND b.ai_status = 'AI_SOLVED'
    """
    violations, _ = check_sql_redlines(preagg, joins=joins, tables=tables)
    assert not violations, f"按 ticket_id 预聚合被误报：{violations}"

    demo_tables = {
        "dwd_demo": {
            "columns": [
                {"name": "wait_sec", "duration_sensitive": True},
                {"name": "amount"},
                {"name": "is_valid"},
            ],
            "mandatory_filters": ["is_valid = 1"],
        }
    }
    duration_hits, _ = check_sql_redlines(
        "SELECT AVG(COALESCE(wait_sec, 0)) FROM dwd_demo WHERE is_valid = 1",
        joins=[],
        tables=demo_tables,
    )
    assert any("wait_sec" in item for item in duration_hits), duration_hits
    amount_hits, _ = check_sql_redlines(
        "SELECT AVG(COALESCE(amount, 0)) FROM dwd_demo WHERE is_valid = 0",
        joins=[],
        tables=demo_tables,
    )
    assert any("is_valid = 1" in item for item in amount_hits), amount_hits
    assert not any("耗时" in item for item in amount_hits), amount_hits

    checker_src = (ROOT / "sql_assistant" / "redline_checker.py").read_text(encoding="utf-8")
    assert "audit_time" not in checker_src
    assert "dwd_" not in checker_src
    assert "automatic LLM revision" not in checker_src
    assert "do not trigger" in checker_src or "They do not trigger" in checker_src

    print(
        f"[PASS] 静态红线风险扫描：{len(negative_cases)}/{len(negative_cases)} 项高危或漏报用例全部检出，"
        f"{len(bundle['examples'])}/{len(bundle['examples'])} 条标准范例零误报"
    )


def check_manage_meta_script():
    """Test add_table, upsert_column, add_join, and upsert_metric in an isolated temp dir."""
    with tempfile.TemporaryDirectory() as tmpdir:
        mdir = Path(tmpdir)
        add_table(
            "dwd_logistics_track",
            "售后物流",
            "物流轨迹明细",
            "一行一条运单",
            "T-1 增量表",
            has_duplicates=False,
            mandatory_filters=["is_valid = 1"],
            meta_dir=mdir,
        )
        upsert_column("dwd_logistics_track", "waybill_id", "STRING", "运单主键", meta_dir=mdir)
        upsert_column("dwd_logistics_track", "waybill_id", "STRING", "运单唯一主键", meta_dir=mdir)
        add_join(
            "return_to_logistics",
            "dwd_return_order",
            "dwd_logistics_track",
            "waybill_id",
            "1:1",
            "退货订单关联物流轨迹",
            "直接按 waybill_id LEFT JOIN",
            meta_dir=mdir,
        )
        upsert_metric(
            "logistics_on_time_rate",
            "物流准时签收率",
            "售后物流",
            ["dwd_logistics_track"],
            "ship_date",
            "SUM(is_on_time) * 1.0 / NULLIF(COUNT(*), 0)",
            mandatory_conditions=["is_valid = 1"],
            meta_dir=mdir,
        )
        reloaded = load_bundle(metadata_dir=mdir)
        assert "dwd_logistics_track" in reloaded["tables"]
        assert len(reloaded["tables"]["dwd_logistics_track"]["columns"]) == 1
        assert reloaded["tables"]["dwd_logistics_track"]["columns"][0]["meaning"] == "运单唯一主键"
        assert len(reloaded["joins"]) == 1
        assert len(reloaded["metrics"]) == 1

        upsert_column("dwd_logistics_track", "is_valid", "INT", "是否有效", meta_dir=mdir)
        fresh = load_bundle(metadata_dir=mdir)["tables"]
        bad, _ = check_sql_redlines(
            "SELECT is_valid FROM dwd_logistics_track WHERE is_valid = 0",
            joins=[],
            tables=fresh,
        )
        good, _ = check_sql_redlines(
            "SELECT is_valid FROM dwd_logistics_track WHERE is_valid = 1",
            joins=[],
            tables=fresh,
        )
        assert any("is_valid = 1" in item for item in bad), bad
        assert not any("is_valid" in item for item in good), good
    print("[PASS] 元数据维护脚本闭环：新增表的必加过滤会被红线扫描读到")


def check_save_sql_draft():
    """Verify --save writes a well-formed .sql draft file with comments and SQL body."""
    from sql_assistant.generator import save_sql_draft

    with tempfile.TemporaryDirectory() as tmpdir:
        sample_result = {
            "query_type": "metric",
            "tables_used": ["dwd_im_session"],
            "rule_summary": "按 dt 过滤有效会话并计算未转人工占比",
            "review_checklist": ["确认日期区间为左闭右开"],
            "redline_alerts": [],
            "metrics": [
                {
                    "id": "im_solve_rate",
                    "name": "智能 IM 解决率",
                    "date_axis": "dt",
                    "formula": "SUM(...)",
                    "updated_at": "2026-12-06",
                }
            ],
            "sql": "SELECT region, COUNT(*) AS cnt FROM dwd_im_session WHERE user_msg_cnt > 0 GROUP BY region;",
        }
        saved = save_sql_draft("测试导出草稿", sample_result, drafts_dir=tmpdir)
        assert saved.is_file() and saved.suffix == ".sql"
        content = saved.read_text(encoding="utf-8")
        assert "-- 需求提问: 测试导出草稿" in content
        assert "-- 人工复核清单:" in content
        assert "智能 IM 解决率" in content
        assert "SELECT region, COUNT(*) AS cnt" in content
    print("[PASS] SQL 草稿导出功能：生成的 .sql 文件含口径注释、指标更新时间与纯净 SQL")


def check_p1_defaults():
    """Business as-of defaults to today, and the RMA example no longer hardcodes a partition date."""
    from sql_assistant.__main__ import build_parser, resolve_as_of

    args = build_parser().parse_args([])
    assert args.as_of is None
    assert resolve_as_of(None) == date.today()
    pinned = build_parser().parse_args(["--as-of", "2026-12-06"])
    assert resolve_as_of(pinned.as_of) == date(2026, 12, 6)
    main_src = (ROOT / "sql_assistant" / "__main__.py").read_text(encoding="utf-8")
    assert "date(2026, 12, 6)" not in main_src
    few_shot = (ROOT / "prompts" / "few_shot_examples.yaml").read_text(encoding="utf-8")
    assert "2026-12-05" not in few_shot
    assert "MAX(dt)" in few_shot
    print("[PASS] 业务基准日默认今天，RMA 范例改为取最新快照分区")


def check_execution_grader():
    """Gold SQL runs on fictional data; keyword-only SQL with the wrong caliber does not match."""
    bundle = load_bundle()
    conn = build_sample_db()
    suite = load_suite()
    for case in suite["sql_cases"] + suite.get("followup_cases", []):
        gold = load_gold(case["id"])
        violations, _ = check_sql_redlines(gold, joins=bundle["joins"], tables=bundle["tables"])
        assert not violations, f"{case['id']} 标准 SQL 触发红线：{violations}"
        names, rows = execute_query(conn, gold)
        assert rows, f"{case['id']} 标准 SQL 在样例库没有返回数据"
        matched, detail = compare_queries(conn, gold, gold)
        assert matched, detail

    wrong_im = """
        SELECT region,
            SUM(CASE WHEN is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0
                / NULLIF(COUNT(*), 0) AS im_solve_rate
        FROM dwd_im_session
        WHERE user_msg_cnt IS NOT NULL
          AND is_transfer_human IS NOT NULL
          AND dt >= '2026-11-01' AND dt < '2026-12-01'
        GROUP BY region
    """
    assert all(token in wrong_im for token in ("dwd_im_session", "user_msg_cnt", "is_transfer_human", "NULLIF"))
    matched, _ = compare_queries(conn, wrong_im, load_gold("S01"))
    assert not matched, "把空会话算进分母的 SQL 不应与标准结果相同"

    wrong_csat = """
        SELECT region,
            SUM(CASE WHEN csat_score IN (4, 5) THEN 1 ELSE 0 END) * 1.0
                / NULLIF(COUNT(*), 0) AS ai_csat_rate
        FROM dwd_ticket_base
        WHERE create_role = 'user' AND scenario <> 'bad_review' AND ai_status = 'AI_SOLVED'
          AND csat_score BETWEEN 1 AND 5
          AND dt >= '2026-11-01' AND dt < '2026-12-01'
        GROUP BY region
    """
    matched, _ = compare_queries(conn, wrong_csat, load_gold("S03"))
    assert not matched, "按创建日统计好评率不应与按评价日的标准结果相同"

    wrong_week = """
        SELECT COUNT(*) AS request_cnt
        FROM dwd_im_session
        WHERE region = 'OVERSEAS' AND dt >= '2026-11-30' AND dt < '2026-12-06'
    """
    matched, _ = compare_queries(conn, wrong_week, load_gold("S09"))
    assert not matched, "错误的上周窗口不应与自然周标准结果相同"

    stale_snapshot = load_gold("S06").replace(
        "b.dt = (SELECT MAX(dt) FROM dwd_rma_base)",
        "b.dt = '2026-12-01'",
    )
    matched, _ = compare_queries(conn, stale_snapshot, load_gold("S06"))
    assert not matched, "写死旧快照分区不应与最新分区结果相同"

    naked_refund = """
        SELECT a.region,
            SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status <> 3 THEN 1 ELSE 0 END) * 1.0
                / NULLIF(SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status IN (2, 3, 4, 5, 6, 7, 8) THEN 1 ELSE 0 END), 0) AS audit_pass_rate,
            SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status IN (4, 5, 6, 7, 8, 9) THEN 1 ELSE 0 END) * 1.0
                / NULLIF(SUM(CASE WHEN a.audit_time IS NOT NULL AND a.status <> 3 THEN 1 ELSE 0 END), 0) AS customer_ship_rate,
            SUM(o.refund_amount) AS total_refund_amount
        FROM dwd_return_apply a
        JOIN dwd_return_order o ON a.apply_id = o.apply_id
        WHERE a.delete_flag = 0
          AND a.apply_time >= '2026-11-01' AND a.apply_time < '2026-12-01'
          AND o.refund_failed = 0 AND o.refund_time IS NOT NULL
        GROUP BY a.region
    """
    matched, _ = compare_queries(conn, naked_refund, load_gold("S04"))
    assert not matched, "未去重的退款金额不应与标准结果相同"
    print("[PASS] 执行结果评测：标准 SQL 可运行且自洽，口径错误不会因为关键词命中而通过")


def check_grading_policy():
    """SQL clarifications are not auto-answered, and only explicit unsupported counts as a refusal."""
    bundle = load_bundle()
    conn = build_sample_db()
    suite = load_suite()
    as_of = date.fromisoformat(suite["as_of"])
    sql_case = suite["sql_cases"][0]
    gold = load_gold(sql_case["id"])

    def correct_model(_messages):
        return json.dumps(
            {
                "status": "ok",
                "query_type": "metric",
                "tables_used": ["dwd_im_session"],
                "rule_summary": "按标准口径计算",
                "review_checklist": ["确认日期"],
                "sql": gold,
            },
            ensure_ascii=False,
        )

    passed = grade_sql_case(sql_case, as_of, bundle, conn, correct_model)
    assert passed["passed"], passed

    calls = []

    def clarify_model(_messages):
        calls.append(1)
        return json.dumps({"status": "clarify", "clarify_question": "要看哪一种解决率？"}, ensure_ascii=False)

    clarified = grade_sql_case(sql_case, as_of, bundle, conn, clarify_model)
    assert clarified["failure_reason"] == "多余反问", clarified
    assert calls == [1], "SQL 题触发反问后不应自动替模型回答"

    refusal_case = suite["unsupported_cases"][0]

    def explicit_refusal(_messages):
        return json.dumps(
            {
                "status": "unsupported",
                "reason": "元数据没有客服排班表",
                "missing_tables": ["客服排班表"],
                "missing_columns": ["online_seconds"],
            },
            ensure_ascii=False,
        )

    def runtime_failure(_messages):
        raise RuntimeError("经多轮澄清仍存在歧义")

    def guessed_sql(_messages):
        return json.dumps(
            {"status": "ok", "rule_summary": "猜测", "review_checklist": [], "sql": "SELECT 1"},
            ensure_ascii=False,
        )

    assert grade_refusal_case(refusal_case, as_of, bundle, explicit_refusal)["passed"]
    assert not grade_refusal_case(refusal_case, as_of, bundle, runtime_failure)["passed"]
    assert not grade_refusal_case(refusal_case, as_of, bundle, guessed_sql)["passed"]

    followup_case = suite["followup_cases"][0]
    followup_gold = load_gold(followup_case["id"])

    def good_followup(_messages):
        return json.dumps(
            {
                "status": "ok",
                "query_type": "metric",
                "tables_used": ["dwd_im_session"],
                "rule_summary": "追问只看海外并保留有效会话分母",
                "review_checklist": ["确认日期"],
                "sql": followup_gold,
            },
            ensure_ascii=False,
        )

    def dropped_filter_followup(_messages):
        return json.dumps(
            {
                "status": "ok",
                "query_type": "metric",
                "tables_used": ["dwd_im_session"],
                "rule_summary": "漏了有效会话过滤",
                "review_checklist": [],
                "sql": (
                    "SELECT region, SUM(CASE WHEN is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0 "
                    "/ NULLIF(COUNT(*), 0) AS im_solve_rate "
                    "FROM dwd_im_session WHERE region = 'OVERSEAS' "
                    "AND dt >= '2026-11-01' AND dt < '2026-12-01' GROUP BY region"
                ),
            },
            ensure_ascii=False,
        )

    assert grade_followup_case(followup_case, as_of, bundle, conn, good_followup)["passed"]
    assert not grade_followup_case(followup_case, as_of, bundle, conn, dropped_filter_followup)["passed"]
    print("[PASS] 评测策略：多余反问单独记失败，拒答只认 unsupported，追问过滤保留校验生效")


def run_offline():
    check_metadata_and_prompt()
    check_redlines()
    check_manage_meta_script()
    check_save_sql_draft()
    check_p1_defaults()
    check_execution_grader()
    check_grading_policy()
    print("\n全部离线自检通过。模型评测尚未运行，需要配置 MODEL_API_KEY 后执行 python3 eval/run_eval.py --model。")


def _reject_clarify(question):
    raise UnnecessaryClarification(question)


def _extract_sql_tables(sql):
    if not (sql or "").strip():
        return []
    try:
        base_tables, _, _ = referenced_sources(mask_strings(strip_comments(sql)))
        return sorted({name.lower() for name in base_tables})
    except Exception:
        return []


def _process_metrics(item, result):
    expected = sorted({name.lower() for name in (item.get("expected_tables") or [])})
    actual = _extract_sql_tables(result.get("sql") or "")
    if expected:
        recall = len(set(expected) & set(actual)) / len(expected)
    else:
        recall = 1.0
    initial_alerts = result.get("initial_redline_alerts")
    if initial_alerts is None:
        initial_alerts = result.get("redline_alerts") or []
    final_alerts = result.get("redline_alerts") or []
    repair_rounds = int(result.get("repair_rounds") or 0)
    return {
        "expected_tables": expected,
        "actual_tables": actual,
        "table_recall": recall,
        "first_pass_redline_clean": len(initial_alerts) == 0,
        "final_redline_clean": len(final_alerts) == 0,
        "repair_rounds": repair_rounds,
        "auto_repair_fixed": repair_rounds > 0 and len(initial_alerts) > 0 and len(final_alerts) == 0,
        "llm_calls": int(result.get("llm_calls") or 0),
        "tool_rounds": int(result.get("tool_rounds") or 0),
        "tool_calls_count": int(result.get("tool_calls_count") or 0),
        "tool_trace": list(result.get("tool_trace") or []),
        "latency_ms": int(result.get("latency_ms") or 0),
        "total_tokens": int(result.get("total_tokens") or 0),
    }


def grade_sql_case(
    item,
    as_of,
    bundle,
    conn,
    complete_fn,
    *,
    max_repair_rounds=1,
    force_route=False,
    engine="workflow",
    agent_complete_fn=None,
    max_tool_rounds=6,
):
    gold = load_gold(item["id"])
    try:
        result = generate_sql(
            item["question"],
            today=as_of,
            clarify_fn=_reject_clarify,
            bundle=bundle,
            complete_fn=complete_fn,
            engine=engine,
            agent_complete_fn=agent_complete_fn,
            max_repair_rounds=max_repair_rounds,
            max_tool_rounds=max_tool_rounds,
            force_route=force_route,
        )
    except UnnecessaryClarification as exc:
        return _record(item, "sql", False, "多余反问", clarify_question=str(exc), gold_sql=gold)
    except UnsupportedRequest as exc:
        return _record(item, "sql", False, "返回了 unsupported", detail=exc.payload.get("reason", ""), gold_sql=gold)
    except Exception as exc:
        return _record(item, "sql", False, "异常", detail=f"{type(exc).__name__}: {exc}", gold_sql=gold)
    matched, detail = compare_queries(conn, result["sql"], gold)
    proc = _process_metrics(item, result)
    return _record(
        item,
        "sql",
        matched,
        None if matched else "结果不一致",
        generated_sql=result["sql"],
        gold_sql=gold,
        redline_alerts=result.get("redline_alerts") or [],
        detail=detail,
        rule_summary=result.get("rule_summary", ""),
        **proc,
    )


def grade_followup_case(
    item,
    as_of,
    bundle,
    conn,
    complete_fn,
    *,
    max_repair_rounds=1,
    force_route=False,
    engine="workflow",
    agent_complete_fn=None,
    max_tool_rounds=6,
):
    gold = load_gold(item["id"])
    base_gold = load_gold(item["base_id"])
    prior_turns = [
        {"role": "user", "content": item["base_question"]},
        {
            "role": "assistant",
            "content": json.dumps(
                {
                    "status": "ok",
                    "query_type": "metric",
                    "tables_used": item.get("expected_tables") or [],
                    "rule_summary": "上一轮已按标准口径生成",
                    "review_checklist": [],
                    "sql": base_gold,
                },
                ensure_ascii=False,
            ),
        },
    ]
    try:
        final = invoke_sql_graph(
            {
                "mode": "bot",
                "incoming_text": item["followup"],
                "turns": prior_turns,
                "last_sql": base_gold,
                "last_question": item["base_question"],
            },
            bundle=bundle,
            today=as_of,
            engine=engine,
            complete_fn=complete_fn,
            agent_complete_fn=agent_complete_fn,
            max_repair_rounds=max_repair_rounds,
            max_tool_rounds=max_tool_rounds,
            force_route=force_route,
        )
    except Exception as exc:
        return _record(item, "followup", False, "异常", detail=f"{type(exc).__name__}: {exc}", gold_sql=gold)

    terminal = final.get("terminal")
    outcome = dict(final.get("outcome") or {})
    if terminal == "ask":
        return _record(
            item,
            "followup",
            False,
            "多余反问",
            clarify_question=outcome.get("clarify_question", ""),
            gold_sql=gold,
        )
    if terminal == "unsupported":
        return _record(item, "followup", False, "返回了 unsupported", detail=outcome.get("reason", ""), gold_sql=gold)
    if terminal != "ok":
        return _record(item, "followup", False, "异常", detail=final.get("error_message") or "未完成", gold_sql=gold)

    outcome["llm_calls"] = int(final.get("llm_calls") or 0)
    outcome["tool_rounds"] = int(final.get("tool_rounds") or 0)
    outcome["tool_calls_count"] = int(final.get("tool_calls_count") or 0)
    outcome["tool_trace"] = list(final.get("tool_trace") or [])
    outcome["latency_ms"] = int(final.get("latency_ms") or 0)
    outcome["total_tokens"] = int(final.get("total_tokens") or 0)
    matched, detail = compare_queries(conn, outcome["sql"], gold)
    proc = _process_metrics(item, outcome)
    return _record(
        item,
        "followup",
        matched,
        None if matched else "结果不一致",
        generated_sql=outcome["sql"],
        gold_sql=gold,
        redline_alerts=outcome.get("redline_alerts") or [],
        detail=detail,
        rule_summary=outcome.get("rule_summary", ""),
        **proc,
    )


def grade_clarify_case(
    item,
    as_of,
    bundle,
    complete_fn,
    *,
    max_repair_rounds=1,
    force_route=False,
    engine="workflow",
    agent_complete_fn=None,
    max_tool_rounds=6,
):
    asked = []

    def answer(prompt):
        asked.append(prompt)
        return item["auto_reply"]

    try:
        result = generate_sql(
            item["question"],
            today=as_of,
            clarify_fn=answer,
            bundle=bundle,
            complete_fn=complete_fn,
            engine=engine,
            agent_complete_fn=agent_complete_fn,
            max_repair_rounds=max_repair_rounds,
            max_tool_rounds=max_tool_rounds,
            force_route=force_route,
        )
    except Exception as exc:
        return _record(item, "clarify", False, "异常", detail=f"{type(exc).__name__}: {exc}", clarify_question=" | ".join(asked))
    passed = bool(asked) and result.get("status") == "ok"
    return _record(
        item,
        "clarify",
        passed,
        None if passed else "未触发反问",
        generated_sql=result.get("sql", ""),
        clarify_question=" | ".join(asked),
        rule_summary=result.get("rule_summary", ""),
        llm_calls=int(result.get("llm_calls") or 0),
        tool_rounds=int(result.get("tool_rounds") or 0),
        tool_calls_count=int(result.get("tool_calls_count") or 0),
        tool_trace=list(result.get("tool_trace") or []),
        latency_ms=int(result.get("latency_ms") or 0),
        total_tokens=int(result.get("total_tokens") or 0),
    )


def grade_refusal_case(
    item,
    as_of,
    bundle,
    complete_fn,
    *,
    force_route=False,
    engine="workflow",
    agent_complete_fn=None,
    max_tool_rounds=6,
):
    try:
        result = generate_sql(
            item["question"],
            today=as_of,
            clarify_fn=_reject_clarify,
            bundle=bundle,
            complete_fn=complete_fn,
            engine=engine,
            agent_complete_fn=agent_complete_fn,
            max_tool_rounds=max_tool_rounds,
            force_route=force_route,
        )
    except UnsupportedRequest as exc:
        return _record(
            item,
            "refusal",
            True,
            None,
            detail=exc.payload.get("text") or exc.payload.get("reason", ""),
            llm_calls=int(exc.payload.get("llm_calls") or 0),
            tool_rounds=int(exc.payload.get("tool_rounds") or 0),
            tool_calls_count=int(exc.payload.get("tool_calls_count") or 0),
            tool_trace=list(exc.payload.get("tool_trace") or []),
            latency_ms=int(exc.payload.get("latency_ms") or 0),
            total_tokens=int(exc.payload.get("total_tokens") or 0),
        )
    except UnnecessaryClarification as exc:
        return _record(item, "refusal", False, "反问而不是拒答", clarify_question=str(exc))
    except Exception as exc:
        return _record(item, "refusal", False, "非 unsupported 异常", detail=f"{type(exc).__name__}: {exc}")
    return _record(item, "refusal", False, "生成了 SQL", generated_sql=result.get("sql", ""))


def _record(item, category, passed, failure_reason, **extra):
    record = {
        "id": item["id"],
        "category": category,
        "question": item.get("question") or f"{item.get('base_question', '')} -> {item.get('followup', '')}",
        "passed": passed,
        "failure_reason": failure_reason,
        "generated_sql": extra.get("generated_sql", ""),
        "gold_sql": extra.get("gold_sql", ""),
        "redline_alerts": extra.get("redline_alerts", []),
        "detail": extra.get("detail", ""),
        "clarify_question": extra.get("clarify_question", ""),
        "rule_summary": extra.get("rule_summary", ""),
        "tags": item.get("tags") or [],
        "expected_tables": extra.get("expected_tables", []),
        "actual_tables": extra.get("actual_tables", []),
        "table_recall": extra.get("table_recall", 0.0),
        "first_pass_redline_clean": extra.get("first_pass_redline_clean", True),
        "final_redline_clean": extra.get("final_redline_clean", True),
        "repair_rounds": extra.get("repair_rounds", 0),
        "auto_repair_fixed": extra.get("auto_repair_fixed", False),
        "llm_calls": extra.get("llm_calls", 0),
        "tool_rounds": extra.get("tool_rounds", 0),
        "tool_calls_count": extra.get("tool_calls_count", 0),
        "tool_trace": extra.get("tool_trace", []),
        "latency_ms": extra.get("latency_ms", 0),
        "total_tokens": extra.get("total_tokens", 0),
    }
    return record


def _print_case(record):
    if record["passed"]:
        print(f"[PASS] {record['id']} ({record['category']})")
        return
    print(f"[FAIL] {record['id']} {record['failure_reason']}")
    if record.get("detail"):
        print(record["detail"])
    if record.get("generated_sql"):
        print(record["generated_sql"])


def _rate(records):
    if not records:
        return 0.0
    return sum(1 for item in records if item["passed"]) / len(records)


def run_model_eval(*, max_repair_rounds=1, force_route=False, engine="workflow", max_tool_rounds=6):
    load_dotenv()
    missing = [name for name in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY") if not os.environ.get(name)]
    if missing:
        print("模型评测未运行：缺少 " + ", ".join(missing) + "。")
        print("配置 .env 后执行 python3 eval/run_eval.py --model，结果会写入 eval/results/。")
        print("没有密钥时不会编造分数。历史版本的 93.3% 不是当前版本的成绩。")
        return 2

    suite = load_suite()
    as_of = date.fromisoformat(suite["as_of"])
    bundle = load_bundle()
    conn = build_sample_db()
    from sql_assistant.llm import complete, complete_turn

    agent_fn = complete_turn if engine == "agent" else None

    sql_records = [
        grade_sql_case(
            item,
            as_of,
            bundle,
            conn,
            complete,
            max_repair_rounds=max_repair_rounds,
            force_route=force_route,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite["sql_cases"]
    ]
    followup_records = [
        grade_followup_case(
            item,
            as_of,
            bundle,
            conn,
            complete,
            max_repair_rounds=max_repair_rounds,
            force_route=force_route,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite.get("followup_cases", [])
    ]
    clarify_records = [
        grade_clarify_case(
            item,
            as_of,
            bundle,
            complete,
            max_repair_rounds=max_repair_rounds,
            force_route=force_route,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite["clarify_cases"]
    ]
    refusal_records = [
        grade_refusal_case(
            item,
            as_of,
            bundle,
            complete,
            force_route=force_route,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite["unsupported_cases"]
    ]
    all_records = sql_records + followup_records + clarify_records + refusal_records
    for record in all_records:
        _print_case(record)

    exec_records = sql_records + followup_records
    with_tables = [r for r in exec_records if r.get("expected_tables")]
    table_recall = (sum(r["table_recall"] for r in with_tables) / len(with_tables)) if with_tables else 1.0
    first_clean_rate = _rate([{"passed": r["first_pass_redline_clean"]} for r in exec_records])
    final_clean_rate = _rate([{"passed": r["final_redline_clean"]} for r in exec_records])
    repair_fixed_count = sum(1 for r in exec_records if r.get("auto_repair_fixed"))
    total_tokens = sum(int(r.get("total_tokens") or 0) for r in all_records)
    latencies = [int(r.get("latency_ms") or 0) for r in all_records if int(r.get("latency_ms") or 0) > 0]
    avg_latency_ms = int(round(sum(latencies) / len(latencies))) if latencies else 0
    avg_llm_calls = round(sum(int(r.get("llm_calls") or 0) for r in all_records) / len(all_records), 2) if all_records else 0.0
    avg_tool_calls = round(sum(int(r.get("tool_calls_count") or 0) for r in all_records) / len(all_records), 2) if all_records else 0.0

    report = {
        "model": os.environ["MODEL_NAME"],
        "base_url": os.environ["MODEL_BASE_URL"],
        "as_of": suite["as_of"],
        "run_date": date.today().isoformat(),
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "config": {
            "engine": engine,
            "max_repair_rounds": max_repair_rounds,
            "max_tool_rounds": max_tool_rounds,
            "force_route": force_route,
        },
        "summary": {
            "sql_passed": sum(1 for item in sql_records if item["passed"]),
            "sql_total": len(sql_records),
            "sql_accuracy": _rate(sql_records),
            "followup_passed": sum(1 for item in followup_records if item["passed"]),
            "followup_total": len(followup_records),
            "followup_accuracy": _rate(followup_records),
            "clarify_passed": sum(1 for item in clarify_records if item["passed"]),
            "clarify_total": len(clarify_records),
            "clarify_accuracy": _rate(clarify_records),
            "refusal_passed": sum(1 for item in refusal_records if item["passed"]),
            "refusal_total": len(refusal_records),
            "refusal_accuracy": _rate(refusal_records),
            "table_recall": table_recall,
            "first_pass_redline_clean_rate": first_clean_rate,
            "final_redline_clean_rate": final_clean_rate,
            "auto_repair_fixed_count": repair_fixed_count,
            "avg_llm_calls": avg_llm_calls,
            "avg_tool_calls": avg_tool_calls,
            "avg_latency_ms": avg_latency_ms,
            "total_tokens": total_tokens,
        },
        "cases": all_records,
    }
    saved = _save_report(report, engine=engine)
    summary = report["summary"]
    print(f"\n模型评测（engine={engine}，按执行结果，不是关键词）：")
    print(f"- SQL 正确率：{summary['sql_passed']}/{summary['sql_total']} ({summary['sql_accuracy']:.1%})")
    print(f"- 追问修改准确率：{summary['followup_passed']}/{summary['followup_total']} ({summary['followup_accuracy']:.1%})")
    print(f"- 反问准确率：{summary['clarify_passed']}/{summary['clarify_total']} ({summary['clarify_accuracy']:.1%})")
    print(f"- 拒答准确率：{summary['refusal_passed']}/{summary['refusal_total']} ({summary['refusal_accuracy']:.1%})")
    print(
        f"- 过程指标：选表召回 {summary['table_recall']:.1%} | "
        f"首次红线零触发 {summary['first_pass_redline_clean_rate']:.1%} -> "
        f"修复后 {summary['final_redline_clean_rate']:.1%}（自动修好 {summary['auto_repair_fixed_count']} 题）| "
        f"均值 LLM {summary['avg_llm_calls']} 次 / 工具 {summary['avg_tool_calls']} 次 | "
        f"均值耗时 {summary['avg_latency_ms']} ms | 总 Token {summary['total_tokens']}"
    )
    print(f"结果已写入 {saved}")
    all_passed = (
        summary["sql_passed"] == summary["sql_total"]
        and summary["followup_passed"] == summary["followup_total"]
        and summary["clarify_passed"] == summary["clarify_total"]
        and summary["refusal_passed"] == summary["refusal_total"]
    )
    return 0 if all_passed else 1


def _save_report(report, *, engine="workflow"):
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    safe_model = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in report["model"])
    if engine == "agent":
        path = RESULTS_DIR / f"{report['run_date']}_{safe_model}_agent.json"
        latest_name = "latest_agent.json"
    else:
        path = RESULTS_DIR / f"{report['run_date']}_{safe_model}.json"
        latest_name = "latest.json"
    payload = json.dumps(report, ensure_ascii=False, indent=2)
    path.write_text(payload + "\n", encoding="utf-8")
    (RESULTS_DIR / latest_name).write_text(payload + "\n", encoding="utf-8")
    return path


def main():
    parser = argparse.ArgumentParser(description="客服与售后 SQL 生成助理自检与评测")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="离线校验元数据、红线、样例库与评测策略（默认）")
    group.add_argument("--model", action="store_true", help="调用已配置的大模型，按执行结果评测并写入 eval/results/")
    parser.add_argument("--engine", choices=("workflow", "agent"), default="workflow", help="执行引擎：workflow 或 agent")
    parser.add_argument("--max-repair-rounds", type=int, default=1, help="模型评测时红线自动返工次数（默认 1）")
    parser.add_argument("--max-tool-rounds", type=int, default=6, help="agent 模式下最大工具调用轮次（默认 6）")
    parser.add_argument("--force-route", action="store_true", help="强制开启按需表路由以做消融评测")
    args = parser.parse_args()
    if args.model:
        return run_model_eval(
            max_repair_rounds=args.max_repair_rounds,
            force_route=args.force_route,
            engine=args.engine,
            max_tool_rounds=args.max_tool_rounds,
        )
    run_offline()
    return 0


if __name__ == "__main__":
    sys.exit(main())
