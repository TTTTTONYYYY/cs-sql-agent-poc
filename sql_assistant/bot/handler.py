"""Conversation logic for one user in one chat. No Feishu SDK imports."""
import threading
from datetime import date

from ..generator import format_unsupported, run_model_turn
from ..loader import build_system_prompt, load_bundle
from .cards import clarify_card, refusal_card, result_card
from .render import render_clarify, render_ok
from .session import SessionStore

_FOLLOWUP_PREFIXES = (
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


class Outgoing:
    def __init__(self, kind, text, card=None, skip=False):
        self.kind = kind
        self.text = text
        self.card = card
        self.skip = skip


class BotHandler:
    def __init__(self, bundle=None, today=None, store=None, complete_fn=None):
        self.bundle = bundle or load_bundle()
        self.today = today or date.today()
        self.store = store or SessionStore()
        self.complete_fn = complete_fn
        self._lock = threading.Lock()

    def handle_text(self, session_key, text, message_id=None):
        with self._lock:
            return self._handle_text(session_key, text, message_id)

    def handle_choice(self, session_key, choice, message_id=None):
        with self._lock:
            return self._handle_choice(session_key, choice, message_id)

    def _handle_text(self, session_key, text, message_id=None):
        session = self.store.get(session_key)
        if self._seen(session, message_id):
            return Outgoing("skip", "", skip=True)
        text = (text or "").strip()
        if not text:
            self.store.save(session)
            return Outgoing("error", "请直接用中文描述取数需求。")
        if text in ("退出", "重新开始", "清空"):
            fresh = type(session)(session.key)
            fresh.seen_message_ids = session.seen_message_ids
            self.store.save(fresh)
            return Outgoing("reset", "已清空本会话上下文。请直接描述新的取数需求。")
        user_content, answering = self._compose(session, text)
        original = session.last_question if answering else text
        if not answering:
            session.last_question = text
        return self._turn(session, user_content, original)

    def _handle_choice(self, session_key, choice, message_id=None):
        session = self.store.get(session_key)
        if self._seen(session, message_id):
            return Outgoing("skip", "", skip=True)
        choice = (choice or "").strip()
        if not choice:
            self.store.save(session)
            return Outgoing("error", "没有收到选项。你也可以直接打字说明口径。")
        session.pending_clarify = False
        return self._turn(session, choice, session.last_question or choice)

    def _compose(self, session, text):
        if session.pending_clarify:
            session.pending_clarify = False
            return text, True
        if session.last_sql and is_followup(text):
            session.clarify_rounds = 0
            wrapped = (
                "请在同一会话的上一轮 SQL 上修改，保留我没有提到的口径、过滤条件、去重方式和时间轴。\n"
                f"上一轮 SQL：\n{session.last_sql}\n\n"
                f"修改要求：{text}"
            )
            return wrapped, False
        session.turns = []
        session.last_sql = ""
        session.clarify_rounds = 0
        session.pending_clarify = False
        return text, False

    def _turn(self, session, user_content, original_text):
        session.turns.append({"role": "user", "content": user_content})
        messages = [
            {"role": "system", "content": build_system_prompt(today=self.today, bundle=self.bundle)},
            *session.turns,
        ]
        try:
            outcome = run_model_turn(
                messages,
                self.bundle,
                question=original_text,
                complete_fn=self.complete_fn,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            session.turns.pop()
            self.store.save(session)
            return Outgoing("error", f"这次没有生成结果：{exc}")

        session.turns.append({"role": "assistant", "content": outcome["raw"]})
        status = outcome["status"]
        if status == "clarify":
            return self._clarify(session, outcome, original_text)
        if status == "unsupported":
            text = format_unsupported(outcome)
            self.store.save(session)
            return Outgoing("unsupported", text, refusal_card(text))

        session.last_sql = outcome["sql"]
        session.pending_clarify = False
        text = render_ok(outcome)
        self.store.save(session)
        return Outgoing("ok", text, result_card(text))

    def _clarify(self, session, outcome, original_text):
        session.pending_clarify = True
        session.clarify_rounds += 1
        if session.clarify_rounds > 2:
            session.pending_clarify = False
            session.turns = []
            self.store.save(session)
            return Outgoing(
                "error",
                "连续澄清仍没有定出口径。请把业务线、指标和时间范围一次说完整，例如「2026 年 11 月各区域的智能 IM 解决率」。",
            )
        options = clarification_options(
            original_text,
            outcome.get("clarify_question", ""),
            outcome.get("clarify_options") or [],
            self.bundle["metrics"],
        )
        text = render_clarify(outcome["clarify_question"], options)
        self.store.save(session)
        return Outgoing("clarify", text, clarify_card(outcome["clarify_question"], options))

    def _seen(self, session, message_id):
        if not message_id:
            return False
        if message_id in session.seen_message_ids:
            return True
        session.seen_message_ids.append(message_id)
        session.seen_message_ids = session.seen_message_ids[-100:]
        return False


def is_followup(text):
    stripped = (text or "").strip()
    if any(stripped.startswith(prefix) for prefix in _FOLLOWUP_PREFIXES):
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
