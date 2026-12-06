"""Single-pass SQL code generator with ambiguity clarification and static redline alerts."""
from datetime import date, datetime
from pathlib import Path

from .llm import complete, parse_json_object
from .loader import ROOT, build_system_prompt, load_bundle
from .redline_checker import check_sql_redlines


def save_sql_draft(question, result, output_path=None, drafts_dir=None):
    """Save generated SQL alongside explanation and checklist as a reviewable .sql draft file."""
    if output_path and output_path != "auto":
        target = Path(output_path)
    else:
        folder = Path(drafts_dir) if drafts_dir else ROOT / "drafts"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        qtype = result.get("query_type", "metric")
        target = folder / f"{stamp}_{qtype}.sql"

    target.parent.mkdir(parents=True, exist_ok=True)
    lines = [
        f"-- 需求提问: {question}",
        f"-- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"-- 查询类型: {result.get('query_type', '')} | 涉及表: {', '.join(result.get('tables_used', []))}",
        f"-- 口径说明: {result.get('rule_summary', '')}",
    ]
    if result.get("review_checklist"):
        lines.append("-- 人工复核清单:")
        for idx, item in enumerate(result["review_checklist"], 1):
            lines.append(f"--   {idx}. {item}")
    if result.get("redline_alerts"):
        lines.append("-- 红线风险提示（执行前请务必人工排查）:")
        for alert in result["redline_alerts"]:
            lines.append(f"--   ! {alert}")
    lines.append("")
    lines.append(result["sql"].rstrip())
    lines.append("")

    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def generate_sql(question, today=None, clarify_fn=input, bundle=None):
    """Generate review-ready SQL code for a business question without auto-repair loops."""
    current_bundle = bundle or load_bundle()
    ref_date = today or date.today()
    system_prompt = build_system_prompt(today=ref_date, bundle=current_bundle)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question},
    ]

    clarifications = 0

    while True:
        raw_reply = complete(messages)
        messages.append({"role": "assistant", "content": raw_reply})

        payload = parse_json_object(raw_reply)
        status = str(payload.get("status", "")).strip().lower()

        if status == "clarify":
            prompt_q = str(payload.get("clarify_question") or payload.get("clarify") or "").strip()
            if not prompt_q:
                raise ValueError("模型返回 clarify 状态但缺少追问内容。")
            if clarifications >= 2:
                raise RuntimeError(f"经多轮澄清仍存在歧义：{prompt_q}")
            clarifications += 1
            user_answer = str(clarify_fn(prompt_q + " "))
            messages.append({"role": "user", "content": user_answer})
            continue

        if status == "unsupported":
            reason = str(payload.get("reason") or payload.get("unsupported") or "超出当前元数据配置范围").strip()
            raise RuntimeError(reason)

        if status != "ok":
            raise ValueError(f"模型返回非预期状态 status={status!r}")

        sql = str(payload.get("sql") or "").strip()
        rule_summary = str(payload.get("rule_summary") or "").strip()
        if not sql or not rule_summary:
            raise ValueError("模型返回的 ok 结果缺少 sql 或 rule_summary。")

        redline_alerts, warnings = check_sql_redlines(sql, joins=current_bundle["joins"])

        checklist = payload.get("review_checklist")
        if not isinstance(checklist, list):
            checklist = []

        tables_used = payload.get("tables_used")
        if not isinstance(tables_used, list):
            tables_used = []

        return {
            "status": "ok",
            "query_type": str(payload.get("query_type") or "metric"),
            "tables_used": tables_used,
            "rule_summary": rule_summary,
            "review_checklist": [str(item) for item in checklist],
            "sql": sql,
            "redline_alerts": redline_alerts,
            "warnings": warnings,
            "clarification_rounds": clarifications,
        }
