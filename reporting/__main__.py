import argparse
import csv
import json
import os
import sqlite3
import sys
from contextlib import closing
from datetime import date
from pathlib import Path
from uuid import uuid4

from .llm import complete, parse_json_object
from .service import CATALOG, PERIOD, SAMPLE, connect, grouped, run, validate


def ask(path, question, today, clarify_fn=input):
    """Translate a natural-language question into a catalog metric query and run it in memory."""
    options = {
        f"{table}.{key}": {
            "board": board["name"],
            "metric": metric["name"],
            "kind": metric.get("kind", "rate" if "denominator" in metric else "count"),
            "date": metric["date"],
            "dimensions": board["dimensions"],
            "grain": board["grain"],
        }
        for table, board in CATALOG.items()
        for key, metric in board["metrics"].items()
    }
    prompt = (
        f"你是企业客服数据分析师。业务基准日 {today}；缺省上个自然月、全部地区。"
        "从目录选择一个指标。若问“解决率”“接待率”等跨场景同名指标且未指明业务线，返回 JSON {\"clarify\": \"追问内容\"}。"
        "涉及未支持的指标/维度或需要同时对比多个指标时返回 {\"unsupported\": \"原因\"}。"
        "否则返回 JSON 对象，包含字段：metric（目录ID）、start、end（YYYY-MM-DD，左闭右开）、"
        "region（all/domestic/overseas）、rule（一句中文口径说明）和 sql。"
        "其中 sql 只能查询 metric_rows，该表由服务端按所选指标、日期和地区预先过滤生成，"
        "可用字段为 event_at、目录声明的 dimensions、n（原子分子）、d（每行1）。"
        "当指标 kind 为 rate 或 avg 时使用 1.0*SUM(n)/NULLIF(SUM(d),0)；"
        "当 kind 为 count 或 amount 时使用 COALESCE(SUM(n),0)。"
        "按问题需要分组并同时输出样本数 COUNT(*) AS sample_size。"
        "market 仅取 domestic/overseas，topic 仅取 general/technical。不要猜测未列出的字段或枚举。只输出 JSON。\n"
        + json.dumps(options, ensure_ascii=False)
    )
    messages = [{"role": "system", "content": prompt}, {"role": "user", "content": question}]
    corrections = clarifications = 0
    while True:
        content = complete(messages)
        messages.append({"role": "assistant", "content": content})
        try:
            plan = parse_json_object(content)
            if plan.get("unsupported"):
                raise RuntimeError(str(plan["unsupported"]))
            if plan.get("clarify"):
                if clarifications == 2:
                    raise RuntimeError("仍需澄清，请缩小问题范围")
                clarifications += 1
                reply = str(clarify_fn(str(plan["clarify"]) + " "))
                messages.append({"role": "user", "content": reply})
                continue
            if not all(isinstance(plan.get(k), str) and plan[k].strip() for k in ("metric", "start", "end", "region", "sql")):
                raise ValueError("查询字段不完整")
            result = run(
                path,
                plan["metric"].strip(),
                plan["start"].strip(),
                plan["end"].strip(),
                plan["region"].strip(),
                lambda dims, formula: plan["sql"],
            )
            if isinstance(plan.get("rule"), str) and plan["rule"].strip():
                result["rule_summary"] = plan["rule"].strip()
            return result
        except (ValueError, sqlite3.Error) as exc:
            if corrections == 2:
                raise
            corrections += 1
            messages.append({"role": "user", "content": "请修正查询：" + str(exc)})


def main():
    p = argparse.ArgumentParser(description="客服与售后指标查询")
    p.add_argument("--db", default=os.getenv("REPORTING_DB"), help="已授权的 SQLite 分析快照")
    p.add_argument("--sample", action="store_true", help="显式使用合成数据")
    p.add_argument("--format", choices=["text", "json", "csv"], default="text")
    sub = p.add_subparsers(dest="action", required=True)
    sub.add_parser("catalog")
    sub.add_parser("check")
    q = sub.add_parser("report")
    q.add_argument("metric")
    q.add_argument("--start", required=True)
    q.add_argument("--end", required=True, help="不含结束日")
    q.add_argument("--region", choices=["domestic", "overseas", "all"], default="all")
    q.add_argument("--by")
    q.add_argument("--period", choices=list(PERIOD))
    a = sub.add_parser("ask")
    a.add_argument("question")
    a.add_argument("--as-of", type=date.fromisoformat)
    args = p.parse_args()
    if args.action == "catalog":
        for table, board in CATALOG.items():
            for key, item in board["metrics"].items():
                kind = item.get("kind", "")
                print(f"{table}.{key}\t{board['name']} / {item['name']}\t{kind}\t{item['date']}\t{', '.join(board['dimensions'])}")
        return
    if not args.sample and not args.db:
        p.error("请选择 --db / REPORTING_DB，或显式指定 --sample")
    path = SAMPLE if args.sample else Path(args.db).expanduser()
    if args.action == "check":
        with closing(connect(path)) as db:
            for table in CATALOG:
                validate(db, table)
        print(f"{len(CATALOG)} 张分析表的字段及声明类型通过检查")
        return
    result = (
        ask(path, args.question, args.as_of or date.today())
        if args.action == "ask"
        else run(path, args.metric, args.start, args.end, args.region, grouped(args.by, args.period))
    )
    result["source"] = "synthetic" if path.resolve() == SAMPLE.resolve() else "configured_snapshot"
    result["query_id"] = uuid4().hex
    if os.getenv("REPORTING_AUDIT"):
        record = {k: result[k] for k in ("query_id", "source", "metric", "start", "end_exclusive", "region", "eligible_rows")}
        from datetime import datetime, timezone
        record["timestamp"] = datetime.now(timezone.utc).isoformat()
        with open(os.environ["REPORTING_AUDIT"], "a", encoding="utf8") as log:
            log.write(json.dumps(record, ensure_ascii=False) + "\n")
    if args.format == "json":
        print(json.dumps(result, ensure_ascii=False, indent=2))
    elif args.format == "csv":
        writer = csv.writer(sys.stdout)
        writer.writerow(result["columns"])
        writer.writerows(result["rows"])
    else:
        print(f"{result['name']} | {result['source']} | [{result['start']}, {result['end_exclusive']}) | {result['region']}")
        print(result["grain"], result["rule_summary"], f"纳入口径记录数：{result['eligible_rows']}",
              result["source_sql"], json.dumps(result["parameters"], ensure_ascii=False), result["sql"], sep="\n")
        print(" | ".join(result["columns"]))
        for row in result["rows"]:
            print(" | ".join("NULL" if v is None else str(v) for v in row))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, sqlite3.Error, EOFError) as error:
        sys.exit(f"查询未完成：{error}")
