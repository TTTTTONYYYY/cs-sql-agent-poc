"""Shared rules for follow-up edits and clarification choices."""

FOLLOWUP_PREFIXES = (
    "改成",
    "改为",
    "改下",
    "换成",
    "只看",
    "再加上",
    "再加",
    "去掉",
    "排除",
    "加上",
    "不要",
    "保留",
    "按周",
    "按月",
    "按天",
    "按日",
)

CLARIFY_LIMIT_MESSAGE = (
    "连续澄清仍没有定出口径。请把业务线、指标和时间范围一次说完整，"
    "例如「2026 年 11 月各区域的智能 IM 解决率」。"
)


def is_followup(text):
    stripped = (text or "").strip()
    if any(stripped.startswith(prefix) for prefix in FOLLOWUP_PREFIXES):
        return True
    if len(stripped) <= 20 and any(word in stripped for word in ("改成", "只看", "换成", "按周", "按月")):
        return True
    return False


def clarification_options(question, clarify_question, model_options, metrics):
    if model_options:
        return list(model_options)
    text = f"{question}\n{clarify_question}"
    if "解决率" in text:
        names = [item["name"] for item in metrics if "解决率" in (item.get("name") or "")]
        if len(names) >= 2:
            return names
    if "退货" in text and any(word in text for word in ("单量", "数量", "多少", "退货单")):
        return [
            "退货申请单量（按申请时间 apply_time）",
            "退款成功单量（按退款时间 refund_time）",
        ]
    return []


def wrap_followup(previous_sql, instruction):
    return (
        "请在同一会话的上一轮 SQL 上修改，保留我没有提到的口径、过滤条件、去重方式和时间轴。\n"
        f"上一轮 SQL：\n{previous_sql}\n\n"
        f"修改要求：{instruction}"
    )
