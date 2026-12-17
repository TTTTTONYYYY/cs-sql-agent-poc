"""Conversation logic for one user in one chat. No Feishu SDK imports."""
import threading
from datetime import date

from ..graph import invoke_sql_graph
from ..loader import load_bundle
from .cards import clarify_card, refusal_card, result_card
from .session import SessionStore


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
        return self._run(session, text, "text")

    def _handle_choice(self, session_key, choice, message_id=None):
        session = self.store.get(session_key)
        if self._seen(session, message_id):
            return Outgoing("skip", "", skip=True)
        choice = (choice or "").strip()
        if not choice:
            self.store.save(session)
            return Outgoing("error", "没有收到选项。你也可以直接打字说明口径。")
        return self._run(session, choice, "choice")

    def _run(self, session, text, incoming_kind):
        try:
            final = invoke_sql_graph(
                {
                    "mode": "bot",
                    "incoming_text": text,
                    "incoming_kind": incoming_kind,
                    "turns": [dict(item) for item in session.turns],
                    "pending_clarify": session.pending_clarify,
                    "clarify_rounds": session.clarify_rounds,
                    "last_sql": session.last_sql,
                    "last_question": session.last_question,
                },
                bundle=self.bundle,
                today=self.today,
                complete_fn=self.complete_fn,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            self.store.save(session)
            return Outgoing("error", f"这次没有生成结果：{exc}")
        session.turns = list(final.get("turns") or [])
        session.pending_clarify = bool(final.get("pending_clarify"))
        session.clarify_rounds = int(final.get("clarify_rounds") or 0)
        session.last_sql = final.get("last_sql") or ""
        session.last_question = final.get("last_question") or ""
        self.store.save(session)
        return _outgoing(final)

    def _seen(self, session, message_id):
        if not message_id:
            return False
        if message_id in session.seen_message_ids:
            return True
        session.seen_message_ids.append(message_id)
        session.seen_message_ids = session.seen_message_ids[-100:]
        return False


def _outgoing(final):
    terminal = final.get("terminal")
    text = final.get("reply_text") or ""
    outcome = final.get("outcome") or {}
    if terminal == "ok":
        return Outgoing("ok", text, result_card(text))
    if terminal == "ask":
        return Outgoing(
            "clarify",
            text,
            clarify_card(outcome.get("clarify_question") or "", outcome.get("clarify_options") or []),
        )
    if terminal == "unsupported":
        return Outgoing("unsupported", text, refusal_card(text))
    return Outgoing("error", text or final.get("error_message") or "这次没有生成结果。")
