"""CLI entrypoint for metadata-driven SQL code generation."""
import argparse
import json
import sys
from datetime import date

from .generator import generate_sql, save_sql_draft
from .loader import inspect_prompt, load_bundle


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
    if result["redline_alerts"]:
        print("[红线风险提示（请人工复核）]")
        for alert in result["redline_alerts"]:
            print(f"  ! {alert}")
    if result["warnings"]:
        for warn in result["warnings"]:
            print(f"[提示] {warn}")


def main():
    parser = argparse.ArgumentParser(description="客服与售后智能 SQL 生成助理（只生成代码，不直连数仓执行）")
    parser.add_argument("question", nargs="?", help="临时取数需求（中文自然语言）")
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 12, 6), help="业务基准日期 YYYY-MM-DD")
    parser.add_argument("--show-prompt", action="store_true", help="查看实际发给大模型的纯文本元数据说明书（不含业务数据）")
    parser.add_argument("--save", nargs="?", const="auto", default=None, help="将生成的 SQL 与口径注释保存为 .sql 草稿文件（可选填路径）")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出结果")
    args = parser.parse_args()

    if args.show_prompt:
        print(inspect_prompt(today=args.as_of))
        return 0

    bundle = load_bundle()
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
            result = generate_sql(question, today=args.as_of, bundle=bundle)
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
        except (ValueError, RuntimeError, OSError) as error:
            print(f"\n未能生成 SQL：{error}", file=sys.stderr)
            if args.question:
                return 1
        if args.question:
            break
    return 0


if __name__ == "__main__":
    sys.exit(main())
