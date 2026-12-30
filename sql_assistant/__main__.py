"""CLI entrypoint for metadata-driven SQL code generation."""
import argparse
import json
import sys
from datetime import date

from .generator import UnsupportedRequest, format_unsupported, generate_sql, save_sql_draft
from .loader import inspect_prompt, load_bundle
from .telemetry import default_trace_store


def _print_result(result):
    print(f"\n[生成类型] {result['query_type']} | 涉及表: {', '.join(result['tables_used']) or '详见 SQL'}")
    print(f"[口径说明] {result['rule_summary']}")
    print("\n--- 可复制到数仓执行的 SQL 代码（请先人工复核） ---")
    print(result["sql"])
    print("--------------------------------------------------")
    if result["review_checklist"]:
        print("[人工复核清单]")
        for idx, item in enumerate(result["review_checklist"], 1):
            print(f"  {idx}. {item}")
    if result.get("metrics"):
        print("[本次指标口径]")
        for metric in result["metrics"]:
            updated = metric.get("updated_at") or "元数据未标注"
            print(f"  - {metric['name']}（{metric['id']}）最近更新：{updated}")
            print(f"    时间轴：{metric.get('date_axis', '')}")
            print(f"    公式：{metric.get('formula', '')}")
    repair_rounds = int(result.get("repair_rounds") or 0)
    initial_alerts = result.get("initial_redline_alerts") or []
    if repair_rounds > 0 and not result["redline_alerts"]:
        print(f"[自动复检修复] 首次草稿触发了 {len(initial_alerts)} 项红线，已自动修正并通过复检。")
        for alert in initial_alerts:
            print(f"  * 已修复：{alert}")
    if result["redline_alerts"]:
        if repair_rounds > 0:
            print(f"[红线风险提示] 已自动尝试修正 {repair_rounds} 次，仍有以下红线风险请人工复核：")
        else:
            print("[红线风险提示（请人工复核）]")
        for alert in result["redline_alerts"]:
            print(f"  ! {alert}")
    if result.get("engine") == "agent":
        trace = " -> ".join(item.get("name", "") for item in (result.get("tool_trace") or [])) or "无工具调用"
        print(
            f"[工具调用] 共 {result.get('tool_calls_count', 0)} 次"
            f"（{result.get('tool_rounds', 0)} 轮，LLM 调用 {result.get('llm_calls', 0)} 次）：{trace}"
        )
    if result["warnings"]:
        for warn in result["warnings"]:
            print(f"[提示] {warn}")


def build_parser():
    parser = argparse.ArgumentParser(description="客服与售后智能 SQL 生成助理（只生成代码，不直连数仓执行）")
    parser.add_argument("question", nargs="?", help="临时取数需求（中文自然语言）")
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=None,
        help="业务基准日期 YYYY-MM-DD，默认今天。评测和回放时再显式指定。",
    )
    parser.add_argument("--show-prompt", action="store_true", help="查看实际发给大模型的纯文本元数据说明书（不含业务数据）")
    parser.add_argument(
        "--engine",
        choices=("workflow", "agent"),
        default="workflow",
        help="执行引擎：workflow（固定路由+单次生成，默认）或 agent（Function Calling 自主查表与自检）",
    )
    parser.add_argument("--max-tool-rounds", type=int, default=6, help="agent 模式下最大工具调用轮次（默认 6）")
    parser.add_argument("--route", action="store_true", help="强制启用按需表路由（表数量较多时默认自动启用）")
    parser.add_argument("--max-tables", type=int, default=6, help="按需路由时优先保留的核心表预算（默认 6）")
    parser.add_argument("--max-repair-rounds", type=int, default=1, help="触发红线后允许自动返工修复的最大次数（默认 1）")
    parser.add_argument("--save", nargs="?", const="auto", default=None, help="将生成的 SQL 与口径注释保存为 .sql 草稿文件（可选填路径）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    return parser


def resolve_as_of(value):
    """Use the given business date, or today when the caller did not pass --as-of."""
    return value or date.today()


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    args.as_of = resolve_as_of(args.as_of)

    if args.show_prompt:
        print(
            inspect_prompt(
                today=args.as_of,
                query=args.question or "",
                force_route=args.route,
                max_tables=args.max_tables,
                engine=args.engine,
            )
        )
        return 0

    bundle = load_bundle()
    trace_store = default_trace_store()
    if not args.question:
        print(f"业务基准日 {args.as_of} | 已加载 {len(bundle['tables'])} 张表、{len(bundle['joins'])} 组关联、{len(bundle['metrics'])} 个指标")
        print("输入你的临时取数需求（或输入「退出」结束）：")

    while True:
        try:
            question = args.question or input("\n取数需求 > ").strip()
            if not question:
                continue
            if question in ("退出", "quit", "exit"):
                break
            result = generate_sql(
                question,
                today=args.as_of,
                bundle=bundle,
                engine=args.engine,
                max_repair_rounds=args.max_repair_rounds,
                max_tool_rounds=args.max_tool_rounds,
                force_route=args.route,
                max_tables=args.max_tables,
                trace_store=trace_store,
            )
            saved_path = save_sql_draft(question, result, output_path=args.save) if args.save else None
            if args.json:
                if saved_path:
                    result["saved_path"] = str(saved_path)
                print(json.dumps(result, ensure_ascii=False, indent=2))
            else:
                _print_result(result)
                if saved_path:
                    print(f"\n[草稿已保存] {saved_path}")
        except (EOFError, KeyboardInterrupt):
            print()
            return 1 if args.question else 0
        except UnsupportedRequest as error:
            print("\n" + format_unsupported(error.payload), file=sys.stderr)
            if args.question:
                return 1
        except (ValueError, RuntimeError, OSError) as error:
            print(f"\n未能生成 SQL：{error}", file=sys.stderr)
            if args.question:
                return 1
        if args.question:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
