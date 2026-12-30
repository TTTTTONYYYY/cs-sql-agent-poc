"""Tests for LLM resilience, JSONL telemetry, feedback flywheel, and AST SQL checks."""
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sql_assistant.feedback import FeedbackStore  # noqa: E402
from sql_assistant.llm import complete_with_meta, get_last_call_meta  # noqa: E402
from sql_assistant.loader import load_bundle  # noqa: E402
from sql_assistant.redline_checker import check_sql_redlines  # noqa: E402
from sql_assistant.sql_ast import check_sql_syntax, find_zero_fill_expressions  # noqa: E402
from sql_assistant.telemetry import TraceStore, summarize_traces  # noqa: E402


class _FakeHTTPResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def _http_error(code, detail):
    return urllib.error.HTTPError(
        url="https://example.invalid/v1/chat/completions",
        code=code,
        msg="err",
        hdrs=None,
        fp=io.BytesIO(detail.encode("utf-8")),
    )


class ResilienceAndFlywheelTest(unittest.TestCase):
    def setUp(self):
        self._prev_env = {
            k: os.environ.get(k)
            for k in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY", "MODEL_JSON_MODE")
        }
        os.environ["MODEL_BASE_URL"] = "https://mock.local/v1"
        os.environ["MODEL_NAME"] = "mock-model"
        os.environ["MODEL_API_KEY"] = "sk-test-only"

    def tearDown(self):
        for k, val in self._prev_env.items():
            if val is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = val

    def test_llm_retries_transient_http_429_and_captures_usage(self):
        calls = []
        sleeps = []

        def fake_urlopen(request, timeout=None):
            del timeout
            calls.append(json.loads(request.data.decode("utf-8")))
            if len(calls) < 3:
                raise _http_error(429, "rate limited")
            return _FakeHTTPResponse(
                {
                    "choices": [{"message": {"content": '{"status":"ok"}'}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150},
                }
            )

        res = complete_with_meta(
            [{"role": "user", "content": "hi"}],
            json_mode=True,
            max_retries=2,
            urlopen_fn=fake_urlopen,
            sleep_fn=sleeps.append,
        )
        self.assertEqual(res["content"], '{"status":"ok"}')
        self.assertEqual(res["retries"], 2)
        self.assertEqual(sleeps, [0.5, 1.0])
        self.assertEqual(res["total_tokens"], 150)
        self.assertEqual(get_last_call_meta()["prompt_tokens"], 120)

    def test_llm_falls_back_when_json_mode_rejected_with_400(self):
        os.environ["MODEL_NAME"] = "mock-no-json-mode"
        seen_payloads = []

        def fake_urlopen(request, timeout=None):
            del timeout
            body = json.loads(request.data.decode("utf-8"))
            seen_payloads.append(body)
            if "response_format" in body:
                raise _http_error(400, "Unsupported parameter: response_format json_object")
            return _FakeHTTPResponse({"choices": [{"message": {"content": '{"status":"ok"}'}}]})

        res = complete_with_meta(
            [{"role": "user", "content": "hi"}],
            json_mode=True,
            max_retries=0,
            urlopen_fn=fake_urlopen,
            sleep_fn=lambda _s: None,
        )
        self.assertEqual(res["content"], '{"status":"ok"}')
        self.assertIn("response_format", seen_payloads[0])
        self.assertNotIn("response_format", seen_payloads[1])

    def test_llm_does_not_retry_http_401(self):
        attempts = []

        def fake_urlopen(_request, timeout=None):
            del timeout
            attempts.append(1)
            raise _http_error(401, "invalid api key")

        with self.assertRaises(ValueError):
            complete_with_meta(
                [{"role": "user", "content": "hi"}],
                max_retries=3,
                urlopen_fn=fake_urlopen,
                sleep_fn=lambda _s: None,
            )
        self.assertEqual(len(attempts), 1)

    def test_trace_store_and_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TraceStore(tmp)
            store.record(
                {
                    "trace_id": "t1",
                    "terminal": "ok",
                    "initial_redline_count": 1,
                    "final_redline_count": 0,
                    "repair_rounds": 1,
                    "latency_ms": 800,
                    "total_tokens": 500,
                }
            )
            store.record(
                {
                    "trace_id": "t2",
                    "terminal": "ok",
                    "initial_redline_count": 0,
                    "final_redline_count": 0,
                    "repair_rounds": 0,
                    "latency_ms": 400,
                    "total_tokens": 300,
                }
            )
            records = TraceStore(tmp).list_records()
            self.assertEqual(len(records), 2)
            summary = summarize_traces(records)
            self.assertEqual(summary["ok_count"], 2)
            self.assertAlmostEqual(summary["first_pass_redline_clean_rate"], 0.5)
            self.assertAlmostEqual(summary["final_redline_clean_rate"], 1.0)
            self.assertAlmostEqual(summary["repair_fix_rate"], 1.0)
            self.assertEqual(summary["total_tokens"], 800)

    def test_feedback_flywheel_stats_export_and_promote(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            store = FeedbackStore(tmp_path / "fb")
            store.record("tr1", "up", question="问题1", sql="SELECT 1", rule_summary="口径1")
            store.record("tr2", "down", question="问题2", sql="SELECT 2", rule_summary="口径2")
            store.attach_correction("tr2", "漏了过滤", corrected_sql="SELECT 2 FROM dwd_im_session")

            st = store.stats()
            self.assertEqual(st["total"], 2)
            self.assertEqual(st["up"], 1)
            self.assertEqual(st["down"], 1)
            self.assertEqual(st["corrected_count"], 1)

            bad_path = tmp_path / "bad.json"
            exported = store.export_badcases(bad_path)
            self.assertEqual(exported, 1)
            bad_data = json.loads(bad_path.read_text(encoding="utf-8"))
            self.assertEqual(bad_data["badcases"][0]["corrected_sql"], "SELECT 2 FROM dwd_im_session")

            ex_path = tmp_path / "examples.yaml"
            self.assertTrue(store.promote_to_fewshot("tr1", examples_path=ex_path))
            self.assertFalse(store.promote_to_fewshot("tr1", examples_path=ex_path))
            self.assertTrue(store.promote_to_fewshot("tr2", examples_path=ex_path))

    def test_sql_ast_syntax_zero_fill_and_equivalents(self):
        self.assertTrue(check_sql_syntax("SELECT 'unclosed FROM dwd_im_session"))
        self.assertTrue(check_sql_syntax("SELECT COUNT(*) FROM dwd_im_session; DROP TABLE dwd_im_session"))
        self.assertEqual(
            find_zero_fill_expressions("SELECT IFNULL(a, 0), NVL(b, 0), COALESCE(c, d, 0) FROM t"),
            [("COALESCE", "c, d"), ("IFNULL", "a"), ("NVL", "b")],
        )

        bundle = load_bundle()
        violations, _ = check_sql_redlines(
            "SELECT COUNT(*) AS cnt FROM dwd_rma_base "
            "WHERE dt = (SELECT MAX(dt) FROM dwd_rma_base) AND NOT (status IN (1, 5))",
            joins=bundle["joins"],
            tables=bundle["tables"],
        )
        self.assertEqual(violations, [])


if __name__ == "__main__":
    unittest.main()
