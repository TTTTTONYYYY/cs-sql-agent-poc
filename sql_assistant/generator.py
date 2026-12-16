"""Single-pass SQL code generator with ambiguity clarification and static redline alerts."""
from datetime import date, datetime
from pathlib import Path

from .llm import complete, parse_json_object
from .loader import ROOT, build_system_prompt, load_bundle
from .redline_checker import check_sql_redlines

DEFAULT_HOW_TO = (
    "运行 python3 -m sql_assistant.manage_meta 补充配置："
    "菜单 [2] 添加缺少的表并写上必加过滤，"
    "[3] 为已有表补充字段，"
    "[4] 登记表间关联，"
    "[5] 登记指标口径。"
    "保存后重新提问即可。"
)


class UnsupportedRequest(Exception):
    """The model explicitly returned status=unsupported."""

    def __init__(self, payload):
        self.payload = payload
        super().__init__(payload.get("reason") or "超出当前元数据配置范围")


def format_unsupported(payload):
    """Explain a refusal and how to extend the metadata. This is not a bare error."""
    lines = ["当前元数据回答不了这个问题，所以没有生成 SQL。", ""]
    reason = str(payload.get("reason") or "超出已配置的表、字段或业务场景。").strip()
    lines.append(f"原因：{reason}")
    missing_tables = _string_list(payload.get("missing_tables"))
    missing_columns = _string_list(payload.get("missing_columns"))
    if missing_tables:
        lines.append("")
        lines.append("缺少的表：")
        lines.extend(f"- {item}" for item in missing_tables)
    if missing_columns:
        lines.append("")
        lines.append("缺少的字段：")
        lines.extend(f"- {item}" for item in missing_columns)
    how = str(payload.get("how_to_fix") or "").strip() or DEFAULT_HOW_TO
    lines.append("")
    lines.append("如何补充配置：")
    lines.append(how)
    return "\n".join(lines)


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
    for metric in result.get("metrics") or []:
        updated = metric.get("updated_at") or "未标注"
        lines.append(f"-- 指标口径: {metric.get('name', '')}（{metric.get('id', '')}）最近更新 {updated}")
        lines.append(f"--   时间轴 {metric.get('date_axis', '')} | 公式 {metric.get('formula', '')}")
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


def run_model_turn(messages, bundle, question="", complete_fn=None):
    """Call the model once and interpret the reply. Does not block on clarification."""
    call = complete_fn or complete
    raw_reply = call(messages)
    outcome = interpret_reply(raw_reply, bundle, question=question)
    outcome["raw"] = raw_reply
    return outcome


def interpret_reply(raw_reply, bundle, question=""):
    """Turn one model JSON reply into ok, clarify, or unsupported."""
    payload = parse_json_object(raw_reply)
    status = str(payload.get("status", "")).strip().lower()

    if status == "clarify":
        prompt_q = str(payload.get("clarify_question") or payload.get("clarify") or "").strip()
        if not prompt_q:
            raise ValueError("模型返回 clarify 状态但缺少追问内容。")
        return {
            "status": "clarify",
            "clarify_question": prompt_q,
            "clarify_options": _string_list(payload.get("clarify_options")),
        }

    if status == "unsupported":
        reason = str(payload.get("reason") or payload.get("unsupported") or "超出当前元数据配置范围").strip()
        normalized = {
            "status": "unsupported",
            "reason": reason,
            "missing_tables": _string_list(payload.get("missing_tables")),
            "missing_columns": _string_list(payload.get("missing_columns")),
            "how_to_fix": str(payload.get("how_to_fix") or "").strip() or DEFAULT_HOW_TO,
        }
        normalized["text"] = format_unsupported(normalized)
        return normalized

    if status != "ok":
        raise ValueError(f"模型返回非预期状态 status={status!r}")

    sql = str(payload.get("sql") or "").strip()
    rule_summary = str(payload.get("rule_summary") or "").strip()
    if not sql or not rule_summary:
        raise ValueError("模型返回的 ok 结果缺少 sql 或 rule_summary。")

    redline_alerts, warnings = check_sql_redlines(
        sql,
        joins=bundle["joins"],
        tables=bundle["tables"],
    )
    checklist = payload.get("review_checklist")
    if not isinstance(checklist, list):
        checklist = []
    tables_used = payload.get("tables_used")
    if not isinstance(tables_used, list):
        tables_used = []

    return {
        "status": "ok",
        "query_type": str(payload.get("query_type") or "metric"),
        "tables_used": [str(item) for item in tables_used],
        "metrics": resolve_metrics(payload, bundle, question),
        "rule_summary": rule_summary,
        "review_checklist": [str(item) for item in checklist],
        "sql": sql,
        "redline_alerts": redline_alerts,
        "warnings": warnings,
    }


def generate_sql(question, today=None, clarify_fn=input, bundle=None, complete_fn=None):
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
        outcome = run_model_turn(messages, current_bundle, question=question, complete_fn=complete_fn)
        messages.append({"role": "assistant", "content": outcome["raw"]})
        status = outcome["status"]

        if status == "clarify":
            if clarifications >= 2:
                raise RuntimeError(f"经多轮澄清仍存在歧义：{outcome['clarify_question']}")
            clarifications += 1
            user_answer = str(clarify_fn(outcome["clarify_question"] + " "))
            messages.append({"role": "user", "content": user_answer})
            continue

        if status == "unsupported":
            raise UnsupportedRequest(outcome)

        outcome["clarification_rounds"] = clarifications
        return outcome


def resolve_metrics(payload, bundle, question=""):
    """Attach official metric definitions, including updated_at when metadata has it."""
    metrics = bundle.get("metrics") or []
    by_id = {item["id"]: item for item in metrics if item.get("id")}
    chosen = []
    seen = set()
    for metric_id in _string_list(payload.get("metrics_used")):
        item = by_id.get(metric_id)
        if item and metric_id not in seen:
            chosen.append(item)
            seen.add(metric_id)
    text = "\n".join(
        [
            question or "",
            str(payload.get("rule_summary") or ""),
        ]
    )
    for item in metrics:
        metric_id = item.get("id")
        name = item.get("name") or ""
        if not metric_id or metric_id in seen or not name:
            continue
        if name in text:
            chosen.append(item)
            seen.add(metric_id)
    return [_public_metric(item, bundle) for item in chosen]


def _public_metric(item, bundle):
    updated = str(item.get("updated_at") or "").strip()
    source = "metric" if updated else ""
    if not updated:
        dates = []
        for table_name in item.get("dependent_tables") or []:
            info = (bundle.get("tables") or {}).get(table_name) or {}
            if info.get("updated_at"):
                dates.append(str(info["updated_at"]))
        if dates:
            updated = max(dates)
            source = "dependent_tables"
    return {
        "id": item.get("id", ""),
        "name": item.get("name", ""),
        "domain": item.get("domain", ""),
        "formula": item.get("formula", ""),
        "date_axis": item.get("date_axis", ""),
        "updated_at": updated,
        "updated_at_source": source,
        "pitfall_note": item.get("pitfall_note", ""),
    }


def _string_list(value):
    if not isinstance(value, list):
        return []
    items = []
    for entry in value:
        text = str(entry).strip()
        if text:
            items.append(text)
    return items
