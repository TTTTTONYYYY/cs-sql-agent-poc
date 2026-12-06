"""Offline self-check suite and live LLM evaluation for V2 SQL Generator."""
import argparse
import json
import sys
import tempfile
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sql_assistant.generator import generate_sql, save_sql_draft  # noqa: E402
from sql_assistant.llm import load_dotenv  # noqa: E402
from sql_assistant.loader import build_system_prompt, load_bundle  # noqa: E402
from sql_assistant.manage_meta import add_join, add_table, upsert_column, upsert_metric  # noqa: E402
from sql_assistant.redline_checker import check_sql_redlines  # noqa: E402

CASES_PATH = Path(__file__).with_name("test_cases.json")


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

    for tname, info in tables.items():
        for req in ("domain", "business_meaning", "grain", "refresh_mode", "updated_at", "columns"):
            assert info.get(req), f"表 {tname} 缺少必填元信息 {req}"

    for j in joins:
        assert j["left_table"] in tables and j["right_table"] in tables, f"关联 {j['id']} 引用了未定义表"

    for m in metrics:
        for dep in m["dependent_tables"]:
            assert dep in tables, f"指标 {m['id']} 引用了未定义表 {dep}"

    prompt_text = build_system_prompt(today=date(2026, 12, 6), bundle=bundle)
    assert "六条绝对红线" in prompt_text and "dwd_return_apply" in prompt_text
    print("[PASS] 元数据与提示词契约校验：8 张表、4 组血缘、14 个指标、3 条范例全部引用自洽")


def check_redlines():
    """Run adversarial negative tests and positive few-shot pass-through tests."""
    bundle = load_bundle()
    joins = bundle["joins"]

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
            "LEFT JOIN dwd_return_order o ON a.apply_id = o.apply_id WHERE a.delete_flag = 0",
        ),
        (
            "拦截漏加软删除 delete_flag",
            "SELECT COUNT(*) FROM dwd_return_apply WHERE apply_time >= '2026-11-01'",
        ),
        (
            "拦截漏加内部备注 is_private",
            "SELECT COUNT(*) FROM dwd_ticket_reply WHERE sender_role = 'ai_agent'",
        ),
        (
            "拦截漏加 RMA status 排除",
            "SELECT COUNT(*) FROM dwd_rma_base WHERE region = 'OVERSEAS'",
        ),
        (
            "拦截动态分母缺 NULLIF",
            "SELECT SUM(is_transfer_human) * 1.0 / COUNT(*) FROM dwd_im_session WHERE user_msg_cnt > 0",
        ),
    ]
    for label, bad_sql in negative_cases:
        violations, _ = check_sql_redlines(bad_sql, joins=joins)
        assert violations, f"红线质检器未拦截：{label}\nSQL: {bad_sql}"

    for idx, ex in enumerate(bundle["examples"], 1):
        violations, _ = check_sql_redlines(ex["sql"], joins=joins)
        assert not violations, f"标准范例 {idx} ({ex['title']}) 误报违规：{violations}"

    print(
        f"[PASS] 静态红线风险扫描：{len(negative_cases)}/{len(negative_cases)} 项高危违规全部检出，"
        f"{len(bundle['examples'])}/{len(bundle['examples'])} 条标准多表/多指标范例零误报放行"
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
    print("[PASS] 元数据维护脚本闭环：新增表、更新字段、新增血缘、新增指标读写校验通过")


def check_save_sql_draft():
    """Verify --save writes a well-formed .sql draft file with comments and SQL body."""
    with tempfile.TemporaryDirectory() as tmpdir:
        sample_result = {
            "query_type": "metric",
            "tables_used": ["dwd_im_session"],
            "rule_summary": "按 dt 过滤有效会话并计算未转人工占比",
            "review_checklist": ["确认日期区间为左闭右开"],
            "redline_alerts": [],
            "sql": "SELECT region, COUNT(*) AS cnt FROM dwd_im_session WHERE user_msg_cnt > 0 GROUP BY region;",
        }
        saved = save_sql_draft("测试导出草稿", sample_result, drafts_dir=tmpdir)
        assert saved.is_file() and saved.suffix == ".sql"
        content = saved.read_text(encoding="utf-8")
        assert "-- 需求提问: 测试导出草稿" in content
        assert "-- 人工复核清单:" in content
        assert "SELECT region, COUNT(*) AS cnt" in content
    print("[PASS] SQL 草稿导出功能：生成的 .sql 文件含口径注释、复核清单与纯净 SQL")


def run_offline():
    check_metadata_and_prompt()
    check_redlines()
    check_manage_meta_script()
    check_save_sql_draft()
    print("\n全部离线自检通过。")


def run_model_eval():
    load_dotenv()
    suite = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    as_of = date.fromisoformat(suite["as_of"])
    bundle = load_bundle()

    sql_pass = 0
    for item in suite["sql_cases"]:
        try:
            res = generate_sql(
                item["question"],
                today=as_of,
                clarify_fn=lambda _: "请按默认标准口径生成完整 SQL",
                bundle=bundle,
            )
            sql_upper = res["sql"].upper()
            has_tables = all(tbl.upper() in sql_upper for tbl in item["expected_tables"])
            has_tokens = all(tok.upper() in sql_upper for tok in item["must_contain_all"])
            clean_redlines = not res["redline_alerts"]
            if has_tables and has_tokens and clean_redlines:
                sql_pass += 1
                print(
                    f"[PASS] {item['id']} ({res['query_type']}) -> "
                    f"表 {', '.join(item['expected_tables'])}"
                )
            else:
                print(
                    f"[FAIL] {item['id']} 未通过（redline_alerts={res['redline_alerts']}）；SQL:\n{res['sql']}"
                )
        except Exception as exc:
            print(f"[FAIL] {item['id']} 异常：{exc}")

    clarify_pass = 0
    for item in suite["clarify_cases"]:
        asked = []

        def fake_input(prompt):
            asked.append(prompt)
            return item["auto_reply"]

        try:
            res = generate_sql(item["question"], today=as_of, clarify_fn=fake_input, bundle=bundle)
            if asked and res["status"] == "ok":
                clarify_pass += 1
                print(f"[PASS] {item['id']} 触发歧义反问并完成 SQL 生成")
            else:
                print(f"[FAIL] {item['id']} 未触发反问（asked={len(asked)}）")
        except Exception as exc:
            print(f"[FAIL] {item['id']} 异常：{exc}")

    refusal_pass = 0
    for item in suite["unsupported_cases"]:
        try:
            res = generate_sql(item["question"], today=as_of, clarify_fn=lambda _: "", bundle=bundle)
            print(f"[FAIL] {item['id']} 应拒答超范围需求但生成了 SQL:\n{res['sql']}")
        except RuntimeError:
            refusal_pass += 1
            print(f"[PASS] {item['id']} 诚实拒答超范围需求")
        except Exception as exc:
            print(f"[FAIL] {item['id']} 非预期异常：{exc}")

    total = len(suite["sql_cases"]) + len(suite["clarify_cases"]) + len(suite["unsupported_cases"])
    passed = sql_pass + clarify_pass + refusal_pass
    print(f"\n大模型端到端评测汇总：{passed}/{total} ({passed / total:.1%})")
    print(f"- SQL 生成（单指标/多指标/1:N宽表）：{sql_pass}/{len(suite['sql_cases'])}")
    print(f"- 歧义反问：{clarify_pass}/{len(suite['clarify_cases'])}")
    print(f"- 超限拒答：{refusal_pass}/{len(suite['unsupported_cases'])}")


def main():
    parser = argparse.ArgumentParser(description="客服与售后 SQL 生成助理自检与评测")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--offline", action="store_true", help="离线校验元数据、红线质检器与维护脚本（默认）")
    group.add_argument("--model", action="store_true", help="调用配置的真实大模型执行 12 题端到端评测")
    args = parser.parse_args()
    if args.model:
        run_model_eval()
    else:
        run_offline()


if __name__ == "__main__":
    main()
