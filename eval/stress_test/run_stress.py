"""36-table realistic enterprise stress test for schema routing, joins, redlines, and LLM accuracy."""
import argparse
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.grader import compare_queries, execute_query  # noqa: E402
from eval.run_eval import (  # noqa: E402
    _print_case,
    _process_metrics,
    _rate,
    _record,
    grade_clarify_case,
    grade_refusal_case,
)
from eval.stress_test.sample_db import build_stress_db  # noqa: E402
from sql_assistant.generator import UnsupportedRequest, generate_sql  # noqa: E402
from sql_assistant.graph import invoke_sql_graph  # noqa: E402
from sql_assistant.llm import load_dotenv  # noqa: E402
from sql_assistant.loader import build_system_prompt, load_bundle  # noqa: E402
from sql_assistant.redline_checker import check_sql_redlines  # noqa: E402
from sql_assistant.retriever import select_context  # noqa: E402

STRESS_DIR = Path(__file__).resolve().parent
META_DIR = STRESS_DIR / "metadata"
CASES_PATH = STRESS_DIR / "cases.json"
GOLD_DIR = STRESS_DIR / "gold"
RESULTS_DIR = STRESS_DIR / "results"


class _UnnecessaryClarify(Exception):
    pass


def load_stress_bundle():
    return load_bundle(metadata_dir=META_DIR)


def load_suite():
    return json.loads(CASES_PATH.read_text(encoding="utf-8"))


def load_gold(case_id):
    return (GOLD_DIR / f"{case_id}.sql").read_text(encoding="utf-8")


def run_offline():
    bundle = load_stress_bundle()
    tables = bundle["tables"]
    joins = bundle["joins"]
    metrics = bundle["metrics"]
    assert len(tables) == 36, f"预期 36 张表，实际 {len(tables)}"
    assert len(joins) == 9, f"预期 9 组关联，实际 {len(joins)}"
    assert len(metrics) == 22, f"预期 22 个指标，实际 {len(metrics)}"

    for j in joins:
        assert j["left_table"] in tables and j["right_table"] in tables, j["id"]
    for m in metrics:
        for dep in m["dependent_tables"]:
            assert dep in tables, f"{m['id']} -> {dep}"

    conn = build_stress_db()
    suite = load_suite()
    as_of = date.fromisoformat(suite["as_of"])
    full_prompt = build_system_prompt(today=as_of, bundle=bundle)

    print(f"[PASS] 压测元数据自洽：{len(tables)} 张表、{len(joins)} 组血缘、{len(metrics)} 个指标（全量 Prompt {len(full_prompt)} 字符）")

    for item in suite["sql_cases"]:
        cid = item["id"]
        gold = load_gold(cid)
        violations, _ = check_sql_redlines(gold, joins=joins, tables=tables)
        assert not violations, f"{cid} 标准 SQL 触发红线：{violations}"
        names, rows = execute_query(conn, gold)
        assert rows, f"{cid} 标准 SQL 在压测库无数据"

        routed = select_context(item["question"], bundle, max_tables=8)
        routed_prompt = build_system_prompt(today=as_of, bundle=bundle, query=item["question"], max_tables=8)
        expected = set(item["expected_tables"])
        selected = set(routed["selected_tables"])
        recall = len(expected & selected) / len(expected)
        ratio = len(routed_prompt) / len(full_prompt)
        print(
            f"[INFO] {cid}: 选表 {len(selected)}/36 (Prompt={ratio:.1%}), "
            f"路由召回={recall:.0%} ({sorted(selected)}) | 金标样例结果={rows}"
        )

    print("\n[PASS] 全部 8 条压测标准 SQL 零红线通过且在 36 表压测库可执行。")


def _grade_stress_sql(
    item,
    as_of,
    bundle,
    conn,
    complete_fn,
    *,
    max_repair_rounds=1,
    max_tables=8,
    route_threshold=8,
    engine="workflow",
    agent_complete_fn=None,
    max_tool_rounds=6,
):
    gold = load_gold(item["id"])
    routed_info = select_context(item["question"], bundle, route_threshold=route_threshold, max_tables=max_tables)

    def _reject(q):
        raise _UnnecessaryClarify(q)

    try:
        if engine == "agent":
            result = generate_sql(
                item["question"],
                today=as_of,
                clarify_fn=_reject,
                bundle=bundle,
                complete_fn=complete_fn,
                engine="agent",
                agent_complete_fn=agent_complete_fn,
                max_repair_rounds=max_repair_rounds,
                max_tool_rounds=max_tool_rounds,
                max_tables=max_tables,
            )
        elif route_threshold <= len(bundle["tables"]):
            result = generate_sql(
                item["question"],
                today=as_of,
                clarify_fn=_reject,
                bundle=bundle,
                complete_fn=complete_fn,
                max_repair_rounds=max_repair_rounds,
                max_tables=max_tables,
            )
        else:
            final = invoke_sql_graph(
                {"mode": "cli", "incoming_text": item["question"]},
                bundle=bundle,
                today=as_of,
                complete_fn=complete_fn,
                clarify_fn=_reject,
                max_repair_rounds=max_repair_rounds,
                max_tables=max_tables,
                route_threshold=route_threshold,
            )
            if final.get("terminal") == "unsupported":
                raise UnsupportedRequest(final.get("outcome") or {})
            if final.get("terminal") != "ok":
                raise RuntimeError(final.get("error_message") or "未完成")
            result = dict(final.get("outcome") or {})
            result["llm_calls"] = int(final.get("llm_calls") or 0)
            result["latency_ms"] = int(final.get("latency_ms") or 0)
            result["total_tokens"] = int(final.get("total_tokens") or 0)
    except _UnnecessaryClarify as exc:
        return _record(item, "sql", False, "多余反问", clarify_question=str(exc), gold_sql=gold)
    except UnsupportedRequest as exc:
        return _record(item, "sql", False, "返回了 unsupported", detail=exc.payload.get("reason", ""), gold_sql=gold)
    except Exception as exc:
        return _record(item, "sql", False, "异常", detail=f"{type(exc).__name__}: {exc}", gold_sql=gold)

    matched, detail = compare_queries(conn, result["sql"], gold)
    proc = _process_metrics(item, result)
    rec = _record(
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
    inspected = list(result.get("routed_tables") or []) if engine == "agent" else routed_info["selected_tables"]
    rec["routed_tables"] = inspected
    expected = set(item.get("expected_tables") or [])
    rec["router_recall"] = (len(expected & set(inspected)) / len(expected)) if expected else 1.0
    return rec


def run_model(*, max_repair_rounds=1, max_tables=8, no_route=False, engine="workflow", max_tool_rounds=6):
    load_dotenv()
    missing = [name for name in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY") if not os.environ.get(name)]
    if missing:
        print("缺少模型环境变量：" + ", ".join(missing))
        return 2

    suite = load_suite()
    as_of = date.fromisoformat(suite["as_of"])
    bundle = load_stress_bundle()
    conn = build_stress_db()
    route_threshold = 100 if no_route else 8
    from sql_assistant.llm import complete, complete_turn

    agent_fn = complete_turn if engine == "agent" else None

    sql_records = [
        _grade_stress_sql(
            item,
            as_of,
            bundle,
            conn,
            complete,
            max_repair_rounds=max_repair_rounds,
            max_tables=max_tables,
            route_threshold=route_threshold,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite["sql_cases"]
    ]
    clarify_records = [
        grade_clarify_case(
            item,
            as_of,
            bundle,
            complete,
            max_repair_rounds=max_repair_rounds,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite.get("clarify_cases", [])
    ]
    refusal_records = [
        grade_refusal_case(
            item,
            as_of,
            bundle,
            complete,
            engine=engine,
            agent_complete_fn=agent_fn,
            max_tool_rounds=max_tool_rounds,
        )
        for item in suite.get("unsupported_cases", [])
    ]

    all_records = sql_records + clarify_records + refusal_records
    for rec in all_records:
        _print_case(rec)
        if rec["category"] == "sql":
            extra = ""
            if engine == "agent":
                extra = f" | LLM={rec.get('llm_calls', 0)} 工具={rec.get('tool_calls_count', 0)}"
            print(
                f"   路由表({len(rec.get('routed_tables') or [])}): {rec.get('routed_tables', [])} | "
                f"路由召回={rec.get('router_recall', 0):.0%} | 选表召回={rec.get('table_recall', 0):.0%} | "
                f"返工={rec.get('repair_rounds', 0)} | 耗时={rec.get('latency_ms', 0)}ms{extra}"
            )

    latencies = [int(r.get("latency_ms") or 0) for r in all_records if int(r.get("latency_ms") or 0) > 0]
    avg_latency_ms = int(round(sum(latencies) / len(latencies))) if latencies else 0
    avg_llm_calls = round(sum(int(r.get("llm_calls") or 0) for r in all_records) / len(all_records), 2) if all_records else 0.0
    avg_tool_calls = round(sum(int(r.get("tool_calls_count") or 0) for r in all_records) / len(all_records), 2) if all_records else 0.0

    summary = {
        "sql_passed": sum(1 for r in sql_records if r["passed"]),
        "sql_total": len(sql_records),
        "sql_accuracy": _rate(sql_records),
        "clarify_passed": sum(1 for r in clarify_records if r["passed"]),
        "clarify_total": len(clarify_records),
        "clarify_accuracy": _rate(clarify_records),
        "refusal_passed": sum(1 for r in refusal_records if r["passed"]),
        "refusal_total": len(refusal_records),
        "refusal_accuracy": _rate(refusal_records),
        "router_recall": sum(r.get("router_recall", 0.0) for r in sql_records) / len(sql_records),
        "table_recall": sum(r.get("table_recall", 0.0) for r in sql_records) / len(sql_records),
        "first_pass_redline_clean_rate": _rate([{"passed": r["first_pass_redline_clean"]} for r in sql_records]),
        "final_redline_clean_rate": _rate([{"passed": r["final_redline_clean"]} for r in sql_records]),
        "auto_repair_fixed_count": sum(1 for r in sql_records if r.get("auto_repair_fixed")),
        "avg_llm_calls": avg_llm_calls,
        "avg_tool_calls": avg_tool_calls,
        "avg_latency_ms": avg_latency_ms,
        "total_tokens": sum(int(r.get("total_tokens") or 0) for r in all_records),
    }

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    mode_tag = "agent" if engine == "agent" else ("noroute" if no_route else "routed")
    out_path = RESULTS_DIR / f"{date.today().isoformat()}_{os.environ['MODEL_NAME']}_{mode_tag}.json"
    report = {
        "model": os.environ["MODEL_NAME"],
        "run_date": date.today().isoformat(),
        "started_at": datetime.now().isoformat(timespec="seconds"),
        "table_count": len(bundle["tables"]),
        "mode": mode_tag,
        "engine": engine,
        "max_tool_rounds": max_tool_rounds,
        "summary": summary,
        "cases": all_records,
    }
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"\n36 表真实复杂场景压测总结（engine={engine}）：")
    print(f"- SQL 正确率：{summary['sql_passed']}/{summary['sql_total']} ({summary['sql_accuracy']:.1%})")
    print(f"- 反问准确率：{summary['clarify_passed']}/{summary['clarify_total']} ({summary['clarify_accuracy']:.1%})")
    print(f"- 拒答准确率：{summary['refusal_passed']}/{summary['refusal_total']} ({summary['refusal_accuracy']:.1%})")
    print(
        f"- 路由召回 {summary['router_recall']:.1%} | SQL 选表召回 {summary['table_recall']:.1%} | "
        f"首次红线零触发 {summary['first_pass_redline_clean_rate']:.1%} -> 修复后 {summary['final_redline_clean_rate']:.1%} "
        f"(自动修好 {summary['auto_repair_fixed_count']} 题) | 均值 LLM {summary['avg_llm_calls']} 次 / 工具 {summary['avg_tool_calls']} 次 | "
        f"均值耗时 {summary['avg_latency_ms']} ms | 总 Token {summary['total_tokens']}"
    )
    print(f"报告已保存：{out_path}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="36 表复杂业务压测")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--model", action="store_true")
    parser.add_argument("--engine", choices=("workflow", "agent"), default="workflow")
    parser.add_argument("--max-repair-rounds", type=int, default=1)
    parser.add_argument("--max-tool-rounds", type=int, default=6)
    parser.add_argument("--max-tables", type=int, default=8)
    parser.add_argument("--no-route", action="store_true")
    args = parser.parse_args()
    if args.model:
        return run_model(
            max_repair_rounds=args.max_repair_rounds,
            max_tables=args.max_tables,
            no_route=args.no_route,
            engine=args.engine,
            max_tool_rounds=args.max_tool_rounds,
        )
    run_offline()
    return 0


if __name__ == "__main__":
    sys.exit(main())
