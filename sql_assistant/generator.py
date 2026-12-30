"""SQL draft protocol and CLI conversation handling."""
from datetime import datetime
from pathlib import Path

from .llm import parse_json_object
from .loader import ROOT, load_bundle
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
    if result.get("status") != "ok" or check_sql_redlines(result.get("sql", ""))[0] != "pass":
        raise ValueError("只能保存已通过风险检查的 SQL 草稿。")
    if output_path and output_path != "auto":
        target = Path(output_path)
    else:
        folder = Path(drafts_dir) if drafts_dir else ROOT / "drafts"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        qtype = "detail" if result.get("query_type") == "detail" else "metric"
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
    lines.append("")
    lines = [line.replace("\r", " ").replace("\n", " ") for line in lines]
    lines.append(result["sql"].rstrip())
    lines.append("")

    target.write_text("\n".join(lines), encoding="utf-8")
    return target


def parse_model_status(raw_reply):
    """Read ok / clarify / unsupported from one model reply. Does not scan SQL."""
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
        return {
            "status": "unsupported",
            "reason": reason,
            "missing_tables": _string_list(payload.get("missing_tables")),
            "missing_columns": _string_list(payload.get("missing_columns")),
            "how_to_fix": str(payload.get("how_to_fix") or "").strip() or DEFAULT_HOW_TO,
        }
    if status != "ok":
        raise ValueError(f"模型返回非预期状态 status={status!r}")
    sql = str(payload.get("sql") or "").strip()
    rule_summary = str(payload.get("rule_summary") or "").strip()
    if not rule_summary:
        raise ValueError("模型返回的 ok 结果缺少 rule_summary。")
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
        "metrics_used": _string_list(payload.get("metrics_used")),
        "rule_summary": rule_summary,
        "review_checklist": [str(item) for item in checklist],
        "sql": sql,
    }


def finalize_ok_outcome(parsed, bundle):
    result = dict(parsed)
    ids = result.pop("metrics_used")
    by_id = {item["id"].casefold(): item for item in bundle["metrics"]}
    result["metrics"] = [
        _public_metric(by_id[key], bundle)
        for key in dict.fromkeys(item.casefold() for item in ids)
        if key in by_id
    ]
    return result


class ClarificationRequired(Exception):
    def __init__(self, outcome):
        self.payload = outcome
        super().__init__(outcome["clarify_question"])


class BlockedDraft(RuntimeError):
    def __init__(self, outcome):
        self.payload = outcome
        super().__init__(f"已暂停交付 SQL。{outcome['reason']}，请人工复核需求。")


def generate_sql(question, today=None, clarify_fn=input, bundle=None, complete_fn=None, *,
                 max_tool_rounds=6, trace_store=None, conversation=None):
    """Resume a new graph invocation after each CLI answer."""
    from .graph import COUNTERS, invoke_sql_graph

    bundle = bundle or load_bundle()
    state = {"mode": "cli", "incoming_text": question}
    if conversation is not None:
        state.update(conversation)
    totals = dict.fromkeys(COUNTERS, 0)
    trace = []
    tables = []
    while True:
        final = invoke_sql_graph(state, bundle=bundle, today=today, complete_fn=complete_fn,
                                 max_tool_rounds=max_tool_rounds, trace_store=trace_store)
        outcome = final["outcome"]
        for key in COUNTERS:
            totals[key] += outcome[key]
        trace.extend(outcome["tool_trace"])
        tables.extend(outcome["inspected_tables"])
        outcome.update(totals, tool_trace=trace, inspected_tables=list(dict.fromkeys(tables)))
        if conversation is not None:
            conversation.clear()
            conversation["turns"] = final["turns"]
        if final["terminal"] != "ask":
            break
        if clarify_fn is None:
            raise ClarificationRequired(outcome)
        answer = clarify_fn(final["reply_text"] + "\n> ")
        state = {**final, "mode": "cli", "incoming_text": answer}
    if final["terminal"] == "unsupported":
        raise UnsupportedRequest(outcome)
    if final["terminal"] == "blocked":
        raise BlockedDraft(outcome)
    if final["terminal"] != "ok":
        raise RuntimeError(final["reply_text"])
    return outcome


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
