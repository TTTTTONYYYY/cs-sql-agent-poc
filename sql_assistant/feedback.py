"""Feedback persistence and bad-case export for SQL generation."""
import argparse
import json
import sys
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class FeedbackStore:
    """Append-only JSONL store for user ratings (up/down) and analyst corrections."""

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else None
        self._lock = threading.Lock()
        self._memory = []

    @property
    def file_path(self):
        if self.directory is None:
            return None
        return self.directory / "feedback.jsonl"

    def _append(self, payload):
        line = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self._memory.append(payload)
            if self.directory is not None:
                self.directory.mkdir(parents=True, exist_ok=True)
                with self.file_path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        return payload

    def record(
        self,
        trace_id,
        rating,
        *,
        session_key="",
        question="",
        sql="",
        rule_summary="",
        redline_alerts=None,
        note="",
        corrected_sql="",
    ):
        norm_rating = "up" if str(rating).strip().lower() in ("up", "like", "good", "1") else "down"
        payload = {
            "event_type": "rating",
            "trace_id": str(trace_id or ""),
            "rating": norm_rating,
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "session_key": str(session_key or ""),
            "question": str(question or ""),
            "sql": str(sql or ""),
            "rule_summary": str(rule_summary or ""),
            "redline_alerts": list(redline_alerts or []),
            "note": str(note or ""),
            "corrected_sql": str(corrected_sql or ""),
        }
        return self._append(payload)

    def attach_correction(self, trace_id, note, *, corrected_sql="", session_key=""):
        payload = {
            "event_type": "correction",
            "trace_id": str(trace_id or ""),
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "session_key": str(session_key or ""),
            "note": str(note or "").strip(),
            "corrected_sql": str(corrected_sql or "").strip(),
        }
        return self._append(payload)

    def list_records(self):
        with self._lock:
            if self.directory is None:
                return list(self._memory)
            if not self.file_path.is_file():
                return []
            records = []
            for raw in self.file_path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line:
                    continue
                try:
                    records.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
            return records

    def merged_records(self):
        """Merge correction events onto rating records by trace_id."""
        ratings = []
        by_trace = {}
        anon_idx = 0
        for item in self.list_records():
            etype = item.get("event_type") or "rating"
            tid = str(item.get("trace_id") or "").strip()
            if etype == "rating":
                copy = dict(item)
                if tid:
                    by_trace[tid] = copy
                else:
                    anon_idx += 1
                    by_trace[f"__anon_{anon_idx}"] = copy
            elif etype == "correction" and tid:
                target = by_trace.get(tid)
                if target is None:
                    target = {
                        "event_type": "rating",
                        "trace_id": tid,
                        "rating": "down",
                        "timestamp": item.get("timestamp") or "",
                        "session_key": item.get("session_key") or "",
                        "question": "",
                        "sql": "",
                        "rule_summary": "",
                        "redline_alerts": [],
                        "note": "",
                        "corrected_sql": "",
                    }
                    by_trace[tid] = target
                if item.get("note"):
                    target["note"] = item["note"]
                if item.get("corrected_sql"):
                    target["corrected_sql"] = item["corrected_sql"]
        ratings.extend(by_trace.values())
        return ratings

    def stats(self):
        merged = self.merged_records()
        total = len(merged)
        up = sum(1 for item in merged if item.get("rating") == "up")
        down = sum(1 for item in merged if item.get("rating") == "down")
        corrected = sum(
            1
            for item in merged
            if (item.get("note") or "").strip() or (item.get("corrected_sql") or "").strip()
        )
        return {
            "total": total,
            "up": up,
            "down": down,
            "satisfaction_rate": (up / total) if total else 0.0,
            "corrected_count": corrected,
        }

    def export_badcases(self, output_path):
        badcases = []
        for idx, item in enumerate(self.merged_records(), 1):
            if item.get("rating") != "down":
                continue
            badcases.append(
                {
                    "id": f"FB{idx:03d}",
                    "trace_id": item.get("trace_id") or "",
                    "question": item.get("question") or "",
                    "generated_sql": item.get("sql") or "",
                    "rule_summary": item.get("rule_summary") or "",
                    "redline_alerts": item.get("redline_alerts") or [],
                    "note": item.get("note") or "",
                    "corrected_sql": item.get("corrected_sql") or "",
                    "timestamp": item.get("timestamp") or "",
                }
            )
        target = Path(output_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps({"badcases": badcases}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        return len(badcases)


def default_feedback_store():
    return FeedbackStore(ROOT / "data" / "feedback")


def main(argv=None):
    parser = argparse.ArgumentParser(description="反馈统计与负例导出")
    parser.add_argument("--stats", action="store_true", help="查看线上满意度与修正统计")
    parser.add_argument("--export-badcases", metavar="PATH", help="导出差评样本到 JSON 文件")
    args = parser.parse_args(argv)

    store = default_feedback_store()
    if args.export_badcases:
        count = store.export_badcases(args.export_badcases)
        print(f"已导出 {count} 条待改进样本到 {args.export_badcases}")
        return 0
    st = store.stats()
    print(
        f"反馈总计：{st['total']} | 👍 准确可用：{st['up']} | 👎 有误待修正：{st['down']} | "
        f"满意率：{st['satisfaction_rate']:.1%} | 附带人工修正说明：{st['corrected_count']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
