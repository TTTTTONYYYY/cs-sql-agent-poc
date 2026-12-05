"""Offline self-check suite and optional live LLM evaluation for the reporting workbench."""
import argparse
import csv
import json
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from reporting.__main__ import ask  # noqa: E402
from reporting.import_snapshot import publish  # noqa: E402
from reporting.llm import load_dotenv  # noqa: E402
from reporting.service import (  # noqa: E402
    CATALOG,
    SAMPLE,
    connect,
    grouped,
    install_query_policy,
    run,
    validate,
    validate_result_sanity,
)

CASES_PATH = Path(__file__).with_name("test_cases.json")


def check_all_34_metrics():
    """Run all 34 catalog metrics over 2026-11 and verify kinds and numeric bounds."""
    total = 0
    for table, board in CATALOG.items():
        for key, metric in board["metrics"].items():
            metric_id = f"{table}.{key}"
            res = run(SAMPLE, metric_id, "2026-11-01", "2026-12-01", "all", grouped(None, None))
            assert res["rows"], f"{metric_id} 未返回汇总行"
            val = res["rows"][0][-1]
            kind = metric.get("kind")
            assert kind in ("rate", "avg", "count", "amount"), f"{metric_id} 缺少合法 kind"
            if val is not None:
                if kind == "rate":
                    assert -1e-9 <= val <= 1 + 1e-9, f"{metric_id} 比率超出 [0,1]: {val}"
                else:
                    assert val >= -1e-9, f"{metric_id} 非比率数值为负: {val}"
            total += 1
    print(f"[PASS] 全量指标冒烟体检：{total}/34 项指标均执行成功且数值区间合法")


def check_report_cases(cases):
    """Run the 11 structured business test cases covering all 9 boards."""
    for item in cases:
        res = run(
            SAMPLE,
            item["metric"],
            item["start"],
            item["end"],
            item["region"],
            grouped(item["by"], item["period"]),
        )
        assert res["kind"] == item["expected_kind"], f"{item['id']} kind 不匹配"
        assert res["eligible_rows"] > 0, f"{item['id']} 样本为 0"
        assert len(res["columns"]) >= 3, f"{item['id']} 返回列数异常"
    print(f"[PASS] 分层业务用例：{len(cases)}/{len(cases)} 题结构化校验通过")


def check_security_and_guardrails():
    """Verify SQLite authorizer blocks dangerous operations and sanity check catches rate > 1."""
    blocked_cases = [
        ("拦截删表 DROP", "DROP TABLE metric_rows"),
        ("拦截删除 DELETE", "DELETE FROM metric_rows"),
        ("拦截读取系统表 sqlite_master", "SELECT name FROM sqlite_master"),
        ("拦截读取未授权表名", "SELECT * FROM chat_visit"),
        ("拦截白名单外函数 random()", "SELECT random() FROM metric_rows"),
    ]
    for label, bad_sql in blocked_cases:
        with closing(sqlite3.connect(":memory:")) as db:
            db.execute("CREATE TABLE metric_rows(event_at TEXT, market TEXT, n NUMERIC, d INTEGER)")
            db.execute("CREATE TABLE chat_visit(x INTEGER)")
            db.execute("INSERT INTO metric_rows VALUES ('2026-11-01', 'domestic', 1, 1)")
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA query_only=ON")
            install_query_policy(db, {"metric_rows"})
            try:
                db.execute(bad_sql).fetchall()
            except sqlite3.Error:
                continue
            raise AssertionError(f"安全策略未拦截：{label} ({bad_sql})")

    # Verify sanity check rejects a rate > 1
    fake_metric = {"kind": "rate", "name": "测试比率"}
    try:
        validate_result_sanity(fake_metric, ["numerator", "sample_size", "value"], [(3, 2, 1.5)])
    except ValueError:
        pass
    else:
        raise AssertionError("数值常识检查未拦截大于 1 的比率结果")

    print("[PASS] 安全白名单与常识护栏：6/6 项对抗测试均成功拦截")


def check_csv_publish_roundtrip():
    """Verify CSV export -> import_snapshot.publish() -> validate() round-trip."""
    with tempfile.TemporaryDirectory() as tmpdir:
        tmp = Path(tmpdir)
        csv_dir = tmp / "csv"
        csv_dir.mkdir()
        sample_values = {
            "TEXT": "2026-11-05 10:00:00",
            "INTEGER": "1",
            "REAL": "88.5",
        }
        for table, board in CATALOG.items():
            fields = board["fields"]
            with (csv_dir / f"{table}.csv").open("w", encoding="utf-8", newline="") as fh:
                writer = csv.writer(fh)
                writer.writerow(["record_key", *fields.keys()])
                row = [f"{table}_1"]
                for fname, ftype in fields.items():
                    if fname == "market":
                        row.append("domestic")
                    else:
                        row.append(sample_values[ftype])
                writer.writerow(row)
        out_db = tmp / "published.db"
        publish(csv_dir, out_db)
        with closing(connect(out_db)) as db:
            for table in CATALOG:
                validate(db, table)
    print(f"[PASS] 企业 CSV 导入发布闭环：{len(CATALOG)}/{len(CATALOG)} 张表发布与字段类型校验通过")


def run_offline():
    if not SAMPLE.is_file():
        raise FileNotFoundError(f"未找到示例库 {SAMPLE}，请先运行 python3 -m reporting.seed")
    suite = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    check_all_34_metrics()
    check_report_cases(suite["report_cases"])
    check_security_and_guardrails()
    check_csv_publish_roundtrip()
    print("\n全部离线自检通过。")


def run_model_eval():
    load_dotenv()
    suite = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    as_of = date.fromisoformat(suite["as_of"])

    report_pass = 0
    for item in suite["report_cases"]:
        expected = run(
            SAMPLE, item["metric"], item["start"], item["end"], item["region"], grouped(item["by"], item["period"])
        )
        try:
            actual = ask(SAMPLE, item["question"], as_of, clarify_fn=lambda _: "请按最贴合的明确口径执行")
            matched = (
                actual["metric"] == expected["metric"]
                and actual["start"] == expected["start"]
                and actual["end_exclusive"] == expected["end_exclusive"]
                and actual["region"] == expected["region"]
                and len(actual["rows"]) == len(expected["rows"])
            )
            if matched:
                report_pass += 1
                print(f"[PASS] {item['id']} -> {actual['metric']}")
            else:
                print(f"[FAIL] {item['id']} 预期 {expected['metric']}，实际 {actual['metric']}")
        except Exception as exc:
            print(f"[FAIL] {item['id']} 异常：{exc}")

    clarify_pass = 0
    for item in suite["clarify_cases"]:
        asked = []

        def fake_input(prompt):
            asked.append(prompt)
            return item["auto_reply"]

        try:
            actual = ask(SAMPLE, item["question"], as_of, clarify_fn=fake_input)
            if asked and actual["metric"] == item["expected_metric"]:
                clarify_pass += 1
                print(f"[PASS] {item['id']} 触发反问澄清并选中 {actual['metric']}")
            else:
                print(f"[FAIL] {item['id']} 未触发反问或选错指标（asked={len(asked)}, metric={actual['metric']}）")
        except Exception as exc:
            print(f"[FAIL] {item['id']} 异常：{exc}")

    refusal_pass = 0
    for item in suite["unsupported_cases"]:
        try:
            res = ask(SAMPLE, item["question"], as_of, clarify_fn=lambda _: "")
            print(f"[FAIL] {item['id']} 应拒答但返回了 {res['metric']}")
        except RuntimeError:
            refusal_pass += 1
            print(f"[PASS] {item['id']} 正确拒答超范围问题")
        except Exception as exc:
            print(f"[FAIL] {item['id']} 非预期异常：{exc}")

    total = len(suite["report_cases"]) + len(suite["clarify_cases"]) + len(suite["unsupported_cases"])
    passed = report_pass + clarify_pass + refusal_pass
    print(f"\n大模型评测汇总：{passed}/{total} ({passed / total:.1%})")
    print(f"- 业务取数：{report_pass}/{len(suite['report_cases'])}")
    print(f"- 歧义反问：{clarify_pass}/{len(suite['clarify_cases'])}")
    print(f"- 超限拒答：{refusal_pass}/{len(suite['unsupported_cases'])}")


def main():
    parser = argparse.ArgumentParser(description="客服与售后分析工作台自检与评测")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="离线跑全量指标、业务用例、安全护栏与导入闭环（默认）")
    group.add_argument("--model", action="store_true", help="调用配置的真实大模型运行 15 题端到端评测")
    args = parser.parse_args()
    if args.model:
        run_model_eval()
    else:
        run_offline()


if __name__ == "__main__":
    main()
