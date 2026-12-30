"""36-table stress test for tool calls and SQL results."""
import argparse
import json
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.grader import execute_query
from eval.run_eval import evaluate, _extract_sql_tables
from eval.stress_test.sample_db import build_stress_db
from sql_assistant.loader import build_agent_system_prompt, load_bundle
from sql_assistant.redline_checker import check_sql_redlines
from sql_assistant.tools import execute_tool

STRESS_DIR = Path(__file__).resolve().parent
META_DIR = STRESS_DIR / "metadata"
CASES_PATH = STRESS_DIR / "cases.json"
GOLD_DIR = STRESS_DIR / "gold"
RESULTS_DIR = STRESS_DIR / "results"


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
    full_prompt = build_agent_system_prompt(today=as_of, bundle=bundle)

    print(f"[PASS] 压测元数据自洽：{len(tables)} 张表、{len(joins)} 组血缘、{len(metrics)} 个指标（目录 Prompt {len(full_prompt)} 字符）")

    for item in suite["sql_cases"]:
        cid = item["id"]
        gold = load_gold(cid)
        assert check_sql_redlines(gold)[0] == "pass", cid
        names, rows = execute_query(conn, gold)
        assert rows, f"{cid} 标准 SQL 在压测库无数据"

        expected = set(item["expected_tables"])
        assert expected <= set(_extract_sql_tables(gold)), cid
        details, meta = execute_tool("get_table_details", {"table_names": sorted(expected)}, bundle)
        assert expected == set(meta["inspected_tables"]), cid
        assert all(name in details for name in expected)
        print(f"[PASS] {cid} 标准 SQL 与表详情，{len(expected)} 张表，{len(rows)} 行")


def run_model(*, max_tool_rounds=6):
    return evaluate(load_suite(), load_stress_bundle(), build_stress_db(), load_gold, RESULTS_DIR, max_tool_rounds)


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true")
    group.add_argument("--model", action="store_true")
    parser.add_argument("--max-tool-rounds", type=int, default=6)
    args = parser.parse_args()
    if args.model:
        run_model(max_tool_rounds=args.max_tool_rounds)
    else:
        run_offline()


if __name__ == "__main__":
    main()
