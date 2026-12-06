"""Core SQL generation loop with ambiguity clarification and redline self-correction."""
from datetime import date

from .llm import complete, parse_json_object
from .loader import build_system_prompt, load_bundle
from .redline_checker import check_sql_redlines


def generate_sql(question, today=None, clarify_fn=input, bundle=None):
    """Generate clean, review-ready SQL for a business question without touching production DB."""
    current_bundle = bundle or load_bundle()
    ref_date = today or date.today()
    system_prompt = build_system_prompt(today=ref_date, bundle=current_bundle)

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": question},
    ]

    clarifications = 0
    repairs = 0

    while True:
        raw_reply = complete(messages)
        messages.append({"role": "assistant", "content": raw_reply})

        try:
            payload = parse_json_object(raw_reply)
        except ValueError as exc:
            if repairs >= 2:
                raise ValueError(f"模型输出经两次重试仍无法解析为 JSON：{exc}") from exc
            repairs += 1
            messages.append({"role": "user", "content": f"格式错误：{exc}。请只输出符合协议的单个 JSON 对象。"})
            continue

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
            if repairs >= 2:
                raise ValueError(f"未知的返回 status={status!r}")
            repairs += 1
            messages.append({"role": "user", "content": "请按协议返回 status 为 ok、clarify 或 unsupported 的 JSON。"})
            continue

        sql = str(payload.get("sql") or "").strip()
        rule_summary = str(payload.get("rule_summary") or "").strip()
        if not sql or not rule_summary:
            if repairs >= 2:
                raise ValueError("模型返回的 ok 结果缺少 sql 或 rule_summary。")
            repairs += 1
            messages.append({"role": "user", "content": "缺少 sql 或 rule_summary 字段，请补全。"})
            continue

        violations, warnings = check_sql_redlines(sql, joins=current_bundle["joins"])
        if violations:
            if repairs >= 2:
                raise ValueError("生成的 SQL 经两次修正仍未通过红线质检：" + "；".join(violations))
            repairs += 1
            feedback = "红线质检未通过，请针对以下问题修正 SQL 并重新输出完整 JSON：\n- " + "\n- ".join(violations)
            messages.append({"role": "user", "content": feedback})
            continue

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
            "warnings": warnings,
            "clarification_rounds": clarifications,
            "repair_rounds": repairs,
        }
