"""Per user and chat conversation state, in memory or on disk."""
import hashlib
import json
import threading
from pathlib import Path


class Session:
    def __init__(self, key):
        self.key = key
        self.turns = []
        self.pending_clarify = False
        self.clarify_rounds = 0
        self.last_sql = ""
        self.last_question = ""
        self.last_trace_id = ""
        self.last_rule_summary = ""
        self.last_redline_alerts = []
        self.awaiting_feedback_trace_id = ""
        self.seen_message_ids = []

    def to_dict(self):
        return {
            "key": self.key,
            "turns": self.turns,
            "pending_clarify": self.pending_clarify,
            "clarify_rounds": self.clarify_rounds,
            "last_sql": self.last_sql,
            "last_question": self.last_question,
            "last_trace_id": self.last_trace_id,
            "last_rule_summary": self.last_rule_summary,
            "last_redline_alerts": self.last_redline_alerts,
            "awaiting_feedback_trace_id": self.awaiting_feedback_trace_id,
            "seen_message_ids": self.seen_message_ids[-100:],
        }

    @classmethod
    def from_dict(cls, data):
        session = cls(data.get("key") or "")
        session.turns = list(data.get("turns") or [])
        session.pending_clarify = bool(data.get("pending_clarify"))
        session.clarify_rounds = int(data.get("clarify_rounds") or 0)
        session.last_sql = data.get("last_sql") or ""
        session.last_question = data.get("last_question") or ""
        session.last_trace_id = data.get("last_trace_id") or ""
        session.last_rule_summary = data.get("last_rule_summary") or ""
        session.last_redline_alerts = list(data.get("last_redline_alerts") or [])
        session.awaiting_feedback_trace_id = data.get("awaiting_feedback_trace_id") or ""
        session.seen_message_ids = list(data.get("seen_message_ids") or [])
        return session


class SessionStore:
    """Save context by user/chat. Pass no directory to keep everything in memory."""

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else None
        self._memory = {}
        self._lock = threading.Lock()

    def get(self, key):
        with self._lock:
            if key in self._memory:
                return self._memory[key]
            loaded = self._read(key)
            session = loaded or Session(key)
            session.key = key
            self._memory[key] = session
            return session

    def save(self, session):
        with self._lock:
            self._memory[session.key] = session
            if self.directory is None:
                return
            self.directory.mkdir(parents=True, exist_ok=True)
            self._path(session.key).write_text(
                json.dumps(session.to_dict(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    def _read(self, key):
        if self.directory is None:
            return None
        path = self._path(key)
        if not path.is_file():
            return None
        return Session.from_dict(json.loads(path.read_text(encoding="utf-8")))

    def _path(self, key):
        digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
        return self.directory / f"{digest}.json"
