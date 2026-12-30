"""Conversation logic for one user in one chat. No Feishu SDK imports."""
import re
import threading
from datetime import date

from ..feedback import FeedbackStore
from ..graph import invoke_sql_graph
from ..loader import load_bundle
from .cards import clarify_card, refusal_card, result_card
from .session import SessionStore

_CORRECTION_PREFIX_RE = re.compile(r"^(?:修正|反馈|纠错)\s*[：:]\s*(.+)$", flags=re.DOTALL)


class Outgoing:
    def __init__(self, kind, text, card=None, skip=False):
        self.kind = kind
        self.text = text
        self.card = card
        self.skip = skip


class BotHandler:
    def __init__(
        self,
        bundle=None,
        today=None,
        store=None,
        complete_fn=None,
        feedback_store=None,
        trace_store=None,
    ):
        self.bundle = bundle or load_bundle()
        self.today = today or date.today()
        self.store = store or SessionStore()
        self.complete_fn = complete_fn
        self.feedback_store = feedback_store if feedback_store is not None else FeedbackStore()
        self.trace_store = trace_store
        self._lock = threading.Lock()

    def handle_text(self, session_key, text, message_id=None):
        with self._lock:
            return self._handle_text(session_key, text, message_id)

    def handle_choice(self, session_key, choice, message_id=None, trace_id=""):
        with self._lock:
            return self._handle_choice(session_key, choice, message_id, trace_id)

    def handle_feedback(self, session_key, rating, trace_id="", message_id=None):
        with self._lock:
            return self._handle_feedback(session_key, rating, trace_id=trace_id, message_id=message_id)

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

        corr_match = _CORRECTION_PREFIX_RE.match(text)
        target_trace = session.awaiting_feedback_trace_id or session.last_trace_id
        if corr_match and target_trace:
            body = corr_match.group(1).strip()
            note, corrected_sql = _split_correction_body(body)
            self.feedback_store.attach_correction(
                target_trace,
                note,
                corrected_sql=corrected_sql,
                session_key=session.key,
            )
            session.awaiting_feedback_trace_id = ""
            self.store.save(session)
            return Outgoing("feedback", f"已记录你对 `{target_trace}` 的修正说明，后续可用于人工评测。")

        session.awaiting_feedback_trace_id = ""
        return self._run(session, text, "text")

    def _handle_choice(self, session_key, choice, message_id=None, trace_id=""):
        session = self.store.get(session_key)
        if self._seen(session, message_id):
            return Outgoing("skip", "", skip=True)
        if not session.pending_clarify or (trace_id and trace_id != session.pending_trace_id):
            self.store.save(session)
            return Outgoing("error", "此选项已过期，请回复最新问题。")
        choice = (choice or "").strip()
        if not choice:
            self.store.save(session)
            return Outgoing("error", "没有收到选项。你也可以直接打字说明口径。")
        session.awaiting_feedback_trace_id = ""
        return self._run(session, choice, "choice")

    def _handle_feedback(self, session_key, rating, trace_id="", message_id=None):
        session = self.store.get(session_key)
        norm_rating = "up" if str(rating).strip().lower() in ("up", "like", "good", "1") else "down"
        dedup_key = f"fb:{message_id}:{norm_rating}" if message_id else None
        if self._seen(session, dedup_key):
            return Outgoing("skip", "", skip=True)

        tid = (trace_id or session.last_trace_id or "").strip()
        if not tid or tid != session.last_trace_id:
            self.store.save(session)
            return Outgoing("error", "请在最新结果卡片上反馈。")
        self.feedback_store.record(
            tid,
            norm_rating,
            session_key=session.key,
            question=session.last_result_question or session.last_question,
            sql=session.last_sql,
            rule_summary=session.last_rule_summary,
        )
        if norm_rating == "up":
            session.awaiting_feedback_trace_id = ""
            self.store.save(session)
            return Outgoing("feedback", f"收到 👍 反馈（trace: `{tid or 'latest'}`），感谢确认！")

        session.awaiting_feedback_trace_id = tid
        self.store.save(session)
        return Outgoing(
            "feedback",
            f"已记录 👎 反馈（trace: `{tid or 'latest'}`）。欢迎直接回复 `修正：你的原因或正确 SQL`，帮助我们沉淀 Bad Case。",
        )

    def _run(self, session, text, incoming_kind):
        try:
            final = invoke_sql_graph(
                {
                    "mode": "bot",
                    "incoming_text": text,
                    "incoming_kind": incoming_kind,
                    "turns": [dict(item) for item in session.turns],
                    "as_of": session.as_of,
                    "pending_clarify": session.pending_clarify,
                    "clarify_rounds": session.clarify_rounds,
                    "last_sql": session.last_sql,
                    "last_question": session.last_question,
                },
                bundle=self.bundle,
                today=self.today,
                complete_fn=self.complete_fn,
                trace_store=self.trace_store,
            )
        except (ValueError, RuntimeError, OSError) as exc:
            self.store.save(session)
            return Outgoing("error", f"这次没有生成结果：{exc}")

        session.turns = list(final.get("turns") or [])
        session.as_of = final["as_of"]
        session.pending_trace_id = final["trace_id"] if final["pending_clarify"] else ""
        session.pending_clarify = bool(final.get("pending_clarify"))
        session.clarify_rounds = int(final.get("clarify_rounds") or 0)
        session.last_question = final.get("last_question") or ""
        outcome = final.get("outcome") or {}
        if final.get("terminal") == "ok":
            session.last_sql = final["last_sql"]
            session.last_result_question = session.last_question
            session.last_trace_id = outcome.get("trace_id") or final.get("trace_id") or ""
            session.last_rule_summary = outcome.get("rule_summary") or ""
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


def _split_correction_body(body):
    sql_match = re.search(r"```(?:sql)?\s*(.*?)\s*```", body, flags=re.IGNORECASE | re.DOTALL)
    if sql_match:
        corrected_sql = sql_match.group(1).strip()
        note = body[: sql_match.start()].strip() or "附带修正 SQL"
        return note, corrected_sql
    upper = body.lstrip().upper()
    if upper.startswith("SELECT ") or upper.startswith("WITH "):
        return "附带修正 SQL", body
    return body, ""


def _outgoing(final):
    terminal = final.get("terminal")
    text = final.get("reply_text") or ""
    outcome = final.get("outcome") or {}
    if terminal == "ok":
        trace_id = outcome.get("trace_id") or final.get("trace_id") or ""
        return Outgoing("ok", text, result_card(text, trace_id=trace_id))
    if terminal == "ask":
        return Outgoing(
            "clarify",
            text,
            clarify_card(outcome["clarify_question"], outcome["clarify_options"], final["trace_id"]),
        )
    if terminal == "blocked":
        return Outgoing("blocked", text)
    if terminal == "unsupported":
        return Outgoing("unsupported", text, refusal_card(text))
    return Outgoing("error", text or final.get("error_message") or "这次没有生成结果。")
