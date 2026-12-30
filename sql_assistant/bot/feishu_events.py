"""Normalize Feishu message and card events without importing the SDK."""
import json
import re


def parse_text_content(message_type, content):
    """Return text, or None when the message type is not something we can answer."""
    if message_type == "text":
        try:
            payload = json.loads(content or "{}")
        except json.JSONDecodeError:
            return ""
        return strip_mentions(str(payload.get("text") or ""))
    if message_type == "post":
        try:
            payload = json.loads(content or "{}")
        except json.JSONDecodeError:
            return ""
        pieces = []
        for row in payload.get("content") or []:
            if not isinstance(row, list):
                continue
            for item in row:
                if isinstance(item, dict) and item.get("tag") == "text":
                    pieces.append(str(item.get("text") or ""))
        return strip_mentions("".join(pieces))
    return None


def strip_mentions(text):
    return re.sub(r"@_user_\d+", "", text or "").strip()


def parse_card_action(value):
    """Parse a Feishu card button payload into choice or feedback action."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            text = value.strip()
            return {"kind": "choice", "choice": text} if text else {"kind": "unknown"}
    if isinstance(value, dict):
        if "feedback" in value:
            return {
                "kind": "feedback",
                "rating": str(value.get("feedback") or "").strip().lower(),
                "trace_id": str(value.get("trace_id") or "").strip(),
            }
        if "choice" in value:
            return {"kind": "choice", "choice": str(value.get("choice") or "").strip(), "trace_id": value.get("trace_id", "")}
    return {"kind": "unknown"}


def choice_from_value(value):
    parsed = parse_card_action(value)
    if parsed.get("kind") == "choice":
        return parsed.get("choice") or ""
    return ""


def session_key(chat_id, user_id):
    return f"{chat_id}:{user_id}"


def handle_feishu_event(handler, event):
    """Dispatch a simplified event dict into the conversation handler.

    event = {
        "type": "message" | "card",
        "chat_id": "...",
        "user_id": "...",
        "text": "...",          # message
        "choice": "...",        # card
        "message_id": "...",
        "sender_type": "user",
    }
    """
    if event.get("sender_type") == "app":
        from .handler import Outgoing

        return Outgoing("skip", "", skip=True)
    key = session_key(event.get("chat_id") or "", event.get("user_id") or "")
    message_id = event.get("message_id")
    kind = event.get("type")
    if kind == "message":
        if event.get("text") is None:
            from .handler import Outgoing

            return Outgoing("error", "请发送文字描述取数需求。图片和文件我暂时不能读。")
        return handler.handle_text(key, event.get("text") or "", message_id=message_id)
    if kind == "card":
        if "feedback" in event and event.get("feedback"):
            return handler.handle_feedback(
                key,
                event.get("feedback") or "",
                trace_id=event.get("trace_id") or "",
                message_id=message_id,
            )
        return handler.handle_choice(key, event.get("choice") or "", message_id=message_id, trace_id=event.get("trace_id", ""))
    from .handler import Outgoing

    return Outgoing("error", "暂不支持这种飞书事件。请发送文字，或点选口径按钮。")
