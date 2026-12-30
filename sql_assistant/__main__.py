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
    trace = " -> ".join(item.get("name", "") for item in (result.get("tool_trace") or [])) or "无工具调用"
    print(
        f"[工具调用] 共 {result.get('tool_calls_count', 0)} 次"
        f"（{result.get('tool_rounds', 0)} 轮，LLM 调用 {result.get('llm_calls', 0)} 次）：{trace}"
    )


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
    parser.add_argument("--max-tool-rounds", type=int, default=6, help="每次输入最大工具调用轮次（默认 6）")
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
        print(inspect_prompt(today=args.as_of, max_tool_rounds=args.max_tool_rounds))
        return 0

    bundle = load_bundle()
    trace_store = default_trace_store()
    if not args.question:
        print(f"业务基准日 {args.as_of} | 已加载 {len(bundle['tables'])} 张表、{len(bundle['joins'])} 组关联、{len(bundle['metrics'])} 个指标")
        print("输入你的临时取数需求（或输入「退出」结束）：")

    conversation = {}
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
                max_tool_rounds=args.max_tool_rounds,
                trace_store=trace_store,
                conversation=conversation,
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
