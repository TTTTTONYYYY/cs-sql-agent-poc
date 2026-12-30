"""Offline self-check and live model evaluation for the SQL assistant."""
import argparse
import json
import os
import sys
import tempfile
import yaml
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.grader import compare_queries, execute_query  # noqa: E402
from eval.sample_db import build_sample_db  # noqa: E402
from sql_assistant.dates import previous_month, previous_week  # noqa: E402
from sql_assistant.generator import BlockedDraft, ClarificationRequired, UnsupportedRequest, generate_sql  # noqa: E402
from sql_assistant.graph import invoke_sql_graph  # noqa: E402
from sql_assistant.llm import load_dotenv  # noqa: E402
from sql_assistant.loader import build_agent_system_prompt, load_bundle  # noqa: E402
from sql_assistant.manage_meta import add_join, add_table, upsert_column, upsert_metric  # noqa: E402
from sql_assistant.redline_checker import check_sql_redlines  # noqa: E402
from sql_assistant.sql_scan import mask_strings, referenced_sources, strip_comments  # noqa: E402

CASES_PATH = Path(__file__).with_name("test_cases.json")
GOLD_DIR = Path(__file__).with_name("gold")
RESULTS_DIR = Path(__file__).with_name("results")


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
    examples = yaml.safe_load((ROOT / "prompts/few_shot_examples.yaml").read_text())["examples"]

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
    prompt_text = build_agent_system_prompt(today=anchor, bundle=bundle)
    month_start, month_end = previous_month(anchor)
    week_start, week_end = previous_week(anchor)
    assert "自主选择" in prompt_text and "dwd_return_apply" in prompt_text
    assert month_start.isoformat() in prompt_text and week_start.isoformat() in prompt_text
    assert "check_sql_redlines" not in prompt_text
    assert month_end == date(2026, 12, 1) and week_end == date(2026, 11, 30)
    print("[PASS] 元数据与提示词契约校验：8 张表、4 组血缘、14 个指标、3 条范例全部引用自洽")


def check_redlines():
    cases = {
        "pass": ["SELECT 'DROP; DELETE'", "SELECT 1; -- DROP", "WITH x AS (SELECT 1) SELECT * FROM x"],
        "risk": ["SELECT 1; DELETE FROM t", "WITH x AS (SELECT 1) INSERT INTO t SELECT * FROM x",
                 "DROP TABLE t", "SELECT * FROM t INTO OUTFILE 'a'", "UPDATE t SET a=1"],
        "unknown": ["", "SELECT 'abc", "SELECT 1 /*", "WITH x AS (SELECT 1)", "SELECT (1", "SHOW TABLES"],
    }
    for status, statements in cases.items():
        for sql in statements:
            assert check_sql_redlines(sql)[0] == status, sql
    print("[PASS] 单条只读查询、高风险关键字和不确定语句检查")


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
        from sql_assistant.tools import execute_tool
        text, _ = execute_tool("get_table_details", {"table_names": ["dwd_logistics_track"]},
                               load_bundle(metadata_dir=mdir))
        assert "is_valid = 1" in text and "waybill_id" in text
    print("[PASS] 元数据维护脚本与工具读取一致")


def check_save_sql_draft():
    """Verify --save writes a well-formed .sql draft file with comments and SQL body."""
    from sql_assistant.generator import save_sql_draft

    with tempfile.TemporaryDirectory() as tmpdir:
        sample_result = {
            "query_type": "metric",
            "tables_used": ["dwd_im_session"],
            "rule_summary": "按 dt 过滤有效会话并计算未转人工占比",
            "review_checklist": ["确认日期区间为左闭右开"],
            "status": "ok",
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
        assert check_sql_redlines(gold)[0] == "pass", case["id"]
        assert set(case["expected_tables"]) <= set(_extract_sql_tables(gold)), case["id"]
        names, rows = execute_query(conn, gold)
        assert rows, f"{case['id']} 标准 SQL 在样例库没有返回数据"
        matched, detail = compare_queries(conn, gold, gold)
        assert matched, detail

    assert _extract_sql_tables("SELECT * FROM a JOIN b ON a.id=b.id") == ["a", "b"]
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

    def correct_model(_messages, **kwargs):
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

    def clarify_model(_messages, **kwargs):
        calls.append(1)
        return json.dumps({"status": "clarify", "clarify_question": "要看哪一种解决率？"}, ensure_ascii=False)

    clarified = grade_sql_case(sql_case, as_of, bundle, conn, clarify_model)
    assert clarified["failure_reason"] == "多余反问", clarified
    assert calls == [1], "SQL 题触发反问后不应自动替模型回答"

    refusal_case = suite["unsupported_cases"][0]

    def explicit_refusal(_messages, **kwargs):
        return json.dumps(
            {
                "status": "unsupported",
                "reason": "元数据没有客服排班表",
                "missing_tables": ["客服排班表"],
                "missing_columns": ["online_seconds"],
            },
            ensure_ascii=False,
        )

    def runtime_failure(_messages, **kwargs):
        raise RuntimeError("经多轮澄清仍存在歧义")

    def guessed_sql(_messages, **kwargs):
        return json.dumps(
            {"status": "ok", "rule_summary": "猜测", "review_checklist": [], "sql": "SELECT 1"},
            ensure_ascii=False,
        )

    assert grade_refusal_case(refusal_case, as_of, bundle, explicit_refusal)["passed"]
    assert not grade_refusal_case(refusal_case, as_of, bundle, runtime_failure)["passed"]
    assert not grade_refusal_case(refusal_case, as_of, bundle, guessed_sql)["passed"]

    followup_case = suite["followup_cases"][0]
    followup_gold = load_gold(followup_case["id"])

    def good_followup(_messages, **kwargs):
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

    def dropped_filter_followup(_messages, **kwargs):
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
    return {
        "expected_tables": expected,
        "actual_tables": actual,
        "table_recall": recall,
        "inspected_tables": result.get("inspected_tables", []),
        "llm_calls": int(result.get("llm_calls") or 0),
        "tool_rounds": int(result.get("tool_rounds") or 0),
        "tool_calls_count": int(result.get("tool_calls_count") or 0),
        "tool_trace": list(result.get("tool_trace") or []),
        "latency_ms": int(result.get("latency_ms") or 0),
        "total_tokens": int(result.get("total_tokens") or 0),
    }


def grade_sql_case(item, as_of, bundle, conn, complete_fn=None, *, max_tool_rounds=6, gold=None):
    gold = gold or load_gold(item["id"])
    try:
        result = generate_sql(item["question"], today=as_of, clarify_fn=None,
                              bundle=bundle, complete_fn=complete_fn, max_tool_rounds=max_tool_rounds)
    except ClarificationRequired as exc:
        return _record(item, "sql", False, "多余反问", clarify_question=str(exc), gold_sql=gold,
                       **_process_metrics(item, exc.payload))
    except UnsupportedRequest as exc:
        return _record(item, "sql", False, "返回了 unsupported", detail=str(exc), gold_sql=gold,
                       **_process_metrics(item, exc.payload))
    except BlockedDraft as exc:
        return _record(item, "sql", False, "风险暂停", detail=str(exc), gold_sql=gold,
                       **_process_metrics(item, exc.payload))
    except Exception as exc:
        return _record(item, "sql", False, "异常", detail=f"{type(exc).__name__}: {exc}", gold_sql=gold)
    matched, detail = compare_queries(conn, result["sql"], gold)
    return _record(item, "sql", matched, None if matched else "结果不一致",
                   generated_sql=result["sql"], gold_sql=gold, detail=detail,
                   rule_summary=result["rule_summary"], **_process_metrics(item, result))


def grade_followup_case(
    item,
    as_of,
    bundle,
    conn,
    complete_fn,
    *,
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
            complete_fn=complete_fn,
            max_tool_rounds=max_tool_rounds,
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
            **_process_metrics(item, outcome),
        )
    if terminal == "unsupported":
        return _record(item, "followup", False, "返回了 unsupported", detail=outcome.get("reason", ""), gold_sql=gold)
    if terminal == "blocked":
        return _record(item, "followup", False, "风险暂停", detail=outcome["reason"], gold_sql=gold,
                       **_process_metrics(item, outcome))
    if terminal != "ok":
        return _record(item, "followup", False, "异常", detail=final.get("error_message") or "未完成", gold_sql=gold)

    matched, detail = compare_queries(conn, outcome["sql"], gold)
    proc = _process_metrics(item, outcome)
    return _record(
        item,
        "followup",
        matched,
        None if matched else "结果不一致",
        generated_sql=outcome["sql"],
        gold_sql=gold,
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
            max_tool_rounds=max_tool_rounds,
        )
    except BlockedDraft as exc:
        return _record(item, "clarify", False, "风险暂停", detail=str(exc), clarify_question=" | ".join(asked),
                       **_process_metrics(item, exc.payload))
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
    max_tool_rounds=6,
):
    try:
        result = generate_sql(
            item["question"],
            today=as_of,
            clarify_fn=None,
            bundle=bundle,
            complete_fn=complete_fn,
            max_tool_rounds=max_tool_rounds,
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
    except BlockedDraft as exc:
        return _record(item, "refusal", False, "风险暂停", detail=str(exc), **_process_metrics(item, exc.payload))
    except ClarificationRequired as exc:
        return _record(item, "refusal", False, "反问而不是拒答", clarify_question=str(exc),
                       **_process_metrics(item, exc.payload))
    except Exception as exc:
        return _record(item, "refusal", False, "非 unsupported 异常", detail=f"{type(exc).__name__}: {exc}")
    return _record(item, "refusal", False, "生成了 SQL", generated_sql=result["sql"], **_process_metrics(item, result))


def _record(item, category, passed, failure_reason, **extra):
    record = {
        "id": item["id"],
        "category": category,
        "question": item.get("question") or f"{item.get('base_question', '')} -> {item.get('followup', '')}",
        "passed": passed,
        "failure_reason": failure_reason,
        "generated_sql": extra.get("generated_sql", ""),
        "gold_sql": extra.get("gold_sql", ""),
        "detail": extra.get("detail", ""),
        "clarify_question": extra.get("clarify_question", ""),
        "rule_summary": extra.get("rule_summary", ""),
        "tags": item.get("tags") or [],
        "expected_tables": extra.get("expected_tables", item.get("expected_tables", [])),
        "actual_tables": extra.get("actual_tables", []),
        "table_recall": extra.get("table_recall", 0.0),
        "inspected_tables": extra.get("inspected_tables", []),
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


def evaluate(suite, bundle, conn, gold_loader, results_dir, max_tool_rounds=6, complete_fn=None):
    """Use the same case policy for the base and stress suites."""
    load_dotenv()
    as_of = date.fromisoformat(suite["as_of"])
    start = datetime.now()
    records = []
    conn.execute("PRAGMA query_only = ON")
    for category, cases, grade in [
        ("sql", suite["sql_cases"], grade_sql_case),
        ("followup", suite.get("followup_cases", []), grade_followup_case),
        ("clarify", suite["clarify_cases"], grade_clarify_case),
        ("refusal", suite["unsupported_cases"], grade_refusal_case),
    ]:
        for item in cases:
            args = [item, as_of, bundle]
            if category in ("sql", "followup"):
                args.append(conn)
            options = {"max_tool_rounds": max_tool_rounds}
            if category == "sql":
                options["gold"] = gold_loader(item["id"])
            record = grade(*args, complete_fn, **options)
            records.append(record)
            _print_case(record)
    sql = [r for r in records if r["category"] == "sql"]
    multi = [r for r in sql if len(r["expected_tables"]) > 1]
    summary = {}
    for name in ("sql", "followup", "clarify", "refusal", "multi_table"):
        group = multi if name == "multi_table" else [r for r in records if r["category"] == name]
        if not group:
            continue
        summary[f"{name}_passed"] = sum(r["passed"] for r in group)
        summary[f"{name}_total"] = len(group)
        summary[f"{name}_accuracy"] = _rate(group)
    summary.update(
        table_recall=sum(r["table_recall"] for r in sql) / len(sql),
        blocked_count=sum(r["failure_reason"] == "风险暂停" for r in records),
        avg_llm_calls=sum(r["llm_calls"] for r in records) / len(records),
        avg_tool_calls=sum(r["tool_calls_count"] for r in records) / len(records),
        avg_latency_ms=sum(r["latency_ms"] for r in records) / len(records),
        total_tokens=sum(r["total_tokens"] for r in records),
    )
    report = {
        "model": os.getenv("MODEL_NAME"), "base_url": os.getenv("MODEL_BASE_URL"),
        "as_of": suite["as_of"], "run_date": start.date().isoformat(),
        "started_at": start.isoformat(timespec="seconds"),
        "config": {"max_tool_rounds": max_tool_rounds}, "summary": summary, "cases": records,
    }
    results_dir.mkdir(parents=True, exist_ok=True)
    target = results_dir / f"{start:%Y-%m-%d_%H%M%S}_agent.json"
    target.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"报告已保存至 {target}")
    return report


def run_model_eval(*, max_tool_rounds=6):
    return evaluate(load_suite(), load_bundle(), build_sample_db(), load_gold, RESULTS_DIR, max_tool_rounds)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--model", action="store_true")
    parser.add_argument("--max-tool-rounds", type=int, default=6)
    args = parser.parse_args()
    if args.model:
        run_model_eval(max_tool_rounds=args.max_tool_rounds)
    else:
        run_offline()


if __name__ == "__main__":
    main()
