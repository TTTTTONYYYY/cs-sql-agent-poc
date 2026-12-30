"""Tests for the three-node graph and its delivery boundary."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from sql_assistant.generator import generate_sql, save_sql_draft
from sql_assistant.graph import get_sql_graph, invoke_sql_graph
from sql_assistant.telemetry import TraceStore


def reply(sql):
    return json.dumps({"status": "ok", "sql": sql, "rule_summary": "测试"})


class LangGraphFlowTest(unittest.TestCase):
    def test_three_nodes(self):
        nodes = set(get_sql_graph().get_graph().nodes) - {"__start__", "__end__"}
        self.assertEqual(nodes, {"call_model", "run_tools", "scan_redlines"})

    def test_scan_only_on_ok(self):
        with patch("sql_assistant.graph.check_sql_redlines", return_value=("pass", "")) as scan:
            for status, extra in [("clarify", {"clarify_question": "哪项？"}), ("unsupported", {"reason": "缺表"})]:
                result = invoke_sql_graph({"incoming_text": "问题"},
                                          complete_fn=lambda *a, **kw: json.dumps({"status": status, **extra}))
                self.assertNotIn("sql", result["outcome"])
            scan.assert_not_called()
            generate_sql("问题", complete_fn=lambda *a, **kw: reply("SELECT 1"))
            scan.assert_called_once_with("SELECT 1")

    def test_blocked_draft_never_saved_or_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            traces = TraceStore(tmp)
            with patch("sql_assistant.graph.check_sql_redlines", side_effect=RuntimeError("故障")):
                result = invoke_sql_graph({"incoming_text": "问题"}, trace_store=traces,
                                          complete_fn=lambda *a, **kw: reply("SELECT 1"))
            self.assertEqual(result["terminal"], "blocked")
            self.assertEqual(result["outcome"]["risk"], "unknown")
            self.assertNotIn("SELECT 1", json.dumps(result))
            self.assertEqual(traces.list_records()[0]["sql"], "")
            with self.assertRaises(ValueError):
                save_sql_draft("问题", result["outcome"], drafts_dir=tmp)
            self.assertFalse(list(Path(tmp).glob("*.sql")))

    def test_clarification_ends_turn_and_resumes(self):
        seen = []
        def model(messages, **kwargs):
            seen.append(messages)
            if len(seen) == 1:
                return json.dumps({"status": "clarify", "clarify_question": "哪种解决率？"})
            return reply("SELECT 1")
        first = invoke_sql_graph({"incoming_text": "上个月解决率"}, complete_fn=model)
        self.assertEqual(first["terminal"], "ask")
        self.assertEqual(len(seen), 1)
        second = invoke_sql_graph({**first, "incoming_text": "IM"}, complete_fn=model)
        self.assertEqual(second["terminal"], "ok")
        self.assertEqual([m["content"] for m in seen[1] if m["role"] == "user"], ["上个月解决率", "IM"])
        self.assertIn("哪种解决率", seen[1][-2]["content"])

    def test_budget_refuses_extra_tools(self):
        def model(messages, **kwargs):
            return {"tool_calls": [{"id": "a", "function": {"name": "search_catalog", "arguments": "{}"}}]}
        with self.assertRaisesRegex(ValueError, "上限"):
            generate_sql("问题", complete_fn=model, max_tool_rounds=1)

    def test_clarification_limit(self):
        def model(messages, **kwargs):
            return json.dumps({"status": "clarify", "clarify_question": "哪项？"})
        with self.assertRaisesRegex(RuntimeError, "连续澄清"):
            generate_sql("问题", complete_fn=model, clarify_fn=lambda _: "不知道")
