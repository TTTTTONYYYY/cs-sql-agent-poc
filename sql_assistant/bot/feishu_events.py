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


def choice_from_value(value):
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except json.JSONDecodeError:
            return value.strip()
    if isinstance(value, dict):
        return str(value.get("choice") or "").strip()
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
        return handler.handle_choice(key, event.get("choice") or "", message_id=message_id)
    from .handler import Outgoing

    return Outgoing("error", "暂不支持这种飞书事件。请发送文字，或点选口径按钮。")
