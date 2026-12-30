"""Local JSONL telemetry store for request latency, tokens, routing, and redline health."""
import json
import sys
import threading
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class TraceStore:
    """Append-only JSONL trace log for observability without storing warehouse data."""

    def __init__(self, directory=None):
        self.directory = Path(directory) if directory else None
        self._lock = threading.Lock()
        self._memory = []

    @property
    def file_path(self):
        if self.directory is None:
            return None
        return self.directory / "requests.jsonl"

    def record(self, entry):
        payload = {
            "trace_id": str(entry.get("trace_id") or ""),
            "timestamp": entry.get("timestamp") or datetime.now().isoformat(timespec="seconds"),
            "mode": str(entry.get("mode") or "cli"),
            "question": str(entry.get("question") or ""),
            "terminal": str(entry.get("terminal") or ""),
            "status": str(entry.get("status") or ""),
            "query_type": str(entry.get("query_type") or ""),
            "routed_tables": list(entry.get("routed_tables") or []),
            "total_tables": int(entry.get("total_tables") or 0),
            "tables_used": list(entry.get("tables_used") or []),
            "metrics_used": list(entry.get("metrics_used") or []),
            "initial_redline_count": int(entry.get("initial_redline_count") or 0),
            "final_redline_count": int(entry.get("final_redline_count") or 0),
            "repair_rounds": int(entry.get("repair_rounds") or 0),
            "clarify_rounds": int(entry.get("clarify_rounds") or 0),
            "llm_calls": int(entry.get("llm_calls") or 0),
            "latency_ms": int(entry.get("latency_ms") or 0),
            "prompt_tokens": int(entry.get("prompt_tokens") or 0),
            "completion_tokens": int(entry.get("completion_tokens") or 0),
            "total_tokens": int(entry.get("total_tokens") or 0),
            "sql": str(entry.get("sql") or ""),
        }
        line = json.dumps(payload, ensure_ascii=False)
        with self._lock:
            self._memory.append(payload)
            if self.directory is not None:
                self.directory.mkdir(parents=True, exist_ok=True)
                with self.file_path.open("a", encoding="utf-8") as handle:
                    handle.write(line + "\n")
        return payload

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


def default_trace_store():
    return TraceStore(ROOT / "data" / "traces")


def _percentile(sorted_values, pct):
    if not sorted_values:
        return 0
    if len(sorted_values) == 1:
        return sorted_values[0]
    rank = (len(sorted_values) - 1) * pct
    low = int(rank)
    high = min(len(sorted_values) - 1, low + 1)
    frac = rank - low
    return int(round(sorted_values[low] + (sorted_values[high] - sorted_values[low]) * frac))


def summarize_traces(records):
    """Compute operational health metrics across recorded request traces."""
    total = len(records)
    status_breakdown = {}
    ok_records = []
    for item in records:
        term = item.get("terminal") or item.get("status") or "unknown"
        status_breakdown[term] = status_breakdown.get(term, 0) + 1
        if term == "ok":
            ok_records.append(item)

    ok_count = len(ok_records)
    first_clean = sum(1 for item in ok_records if int(item.get("initial_redline_count") or 0) == 0)
    final_clean = sum(1 for item in ok_records if int(item.get("final_redline_count") or 0) == 0)
    repaired_attempts = [item for item in ok_records if int(item.get("repair_rounds") or 0) > 0]
    repaired_fixed = sum(1 for item in repaired_attempts if int(item.get("final_redline_count") or 0) == 0)

    latencies = sorted(int(item.get("latency_ms") or 0) for item in records if int(item.get("latency_ms") or 0) > 0)
    total_tokens = sum(int(item.get("total_tokens") or 0) for item in records)

    return {
        "total_requests": total,
        "status_breakdown": status_breakdown,
        "ok_count": ok_count,
        "first_pass_redline_clean_rate": (first_clean / ok_count) if ok_count else 0.0,
        "final_redline_clean_rate": (final_clean / ok_count) if ok_count else 0.0,
        "repair_attempts": len(repaired_attempts),
        "repair_fixed": repaired_fixed,
        "repair_fix_rate": (repaired_fixed / len(repaired_attempts)) if repaired_attempts else 0.0,
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "total_tokens": total_tokens,
    }


def format_summary(summary):
    lines = [
        f"总请求数：{summary['total_requests']} | 成功生成 SQL：{summary['ok_count']}",
        f"状态分布：{summary['status_breakdown']}",
        f"首次红线零触发率：{summary['first_pass_redline_clean_rate']:.1%} | 最终红线零触发率：{summary['final_redline_clean_rate']:.1%}",
        f"自动返工次数：{summary['repair_attempts']} | 返工修复成功：{summary['repair_fixed']} ({summary['repair_fix_rate']:.1%})",
        f"延迟 P50 / P95：{summary['p50_latency_ms']} ms / {summary['p95_latency_ms']} ms",
        f"累计 Token 消耗：{summary['total_tokens']}",
    ]
    return "\n".join(lines)


def main(argv=None):
    del argv
    store = default_trace_store()
    summary = summarize_traces(store.list_records())
    print(format_summary(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
