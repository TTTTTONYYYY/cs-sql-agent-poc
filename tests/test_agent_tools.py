"""Offline unit tests for Function Calling tools, LLM payload handling, and agent LangGraph loop."""
import io
import json
import os
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sql_assistant.generator import UnsupportedRequest, generate_sql  # noqa: E402
from sql_assistant.graph import invoke_sql_graph  # noqa: E402
from sql_assistant.llm import complete_with_meta  # noqa: E402
from sql_assistant.loader import inspect_prompt, load_bundle  # noqa: E402
from sql_assistant.tools import AGENT_TOOLS, execute_tool  # noqa: E402

AS_OF = date(2026, 12, 6)
OK_SQL = (
    "SELECT region, SUM(CASE WHEN user_msg_cnt > 0 AND is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0 "
    "/ NULLIF(SUM(CASE WHEN user_msg_cnt > 0 THEN 1 ELSE 0 END), 0) AS im_solve_rate "
    "FROM dwd_im_session "
    "WHERE dt >= '2026-11-01' AND dt < '2026-12-01' "
    "GROUP BY region"
)
VIOLATING_SQL = "SELECT AVG(COALESCE(audit_time, 0)) FROM dwd_return_apply"


def ok_json(sql=OK_SQL, summary="按 dt 统计 2026-11 月各区域 IM 解决率"):
    return json.dumps(
        {
            "status": "ok",
            "query_type": "metric",
            "tables_used": ["dwd_im_session"],
            "metrics_used": ["im_solve_rate"],
            "rule_summary": summary,
            "review_checklist": ["确认日期区间"],
            "sql": sql,
        },
        ensure_ascii=False,
    )


class ScriptAgentModel:
    def __init__(self, turns):
        self.turns = list(turns)
        self.seen = []

    def __call__(self, messages, *, tools=None, tool_choice=None):
        self.seen.append(
            {
                "messages": list(messages),
                "has_tools": bool(tools),
                "tool_choice": tool_choice,
            }
        )
        reply = self.turns.pop(0)
        return {
            "content": reply.get("content", ""),
            "tool_calls": reply.get("tool_calls", []),
            "latency_ms": 120,
            "prompt_tokens": 100,
            "completion_tokens": 40,
            "total_tokens": 140,
        }


class _FakeHTTPResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False


class AgentToolsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bundle = load_bundle()

    def test_search_catalog_keyword_and_empty_fallback(self):
        text, meta = execute_tool("search_catalog", json.dumps({"keyword": "退货 审核"}), self.bundle)
        self.assertEqual(meta, {})
        self.assertIn("dwd_return_apply", text)

        full_text, _ = execute_tool("search_catalog", json.dumps({"keyword": ""}), self.bundle)
        self.assertIn("全量表目录概览", full_text)
        self.assertIn("dwd_im_session", full_text)

    def test_get_table_details_attaches_joins_and_warns_missing(self):
        text, meta = execute_tool(
            "get_table_details",
            json.dumps({"table_names": ["dwd_return_apply", "nonexistent_table"]}),
            self.bundle,
        )
        self.assertEqual(meta["inspected_tables"], ["dwd_return_apply"])
        self.assertIn("delete_flag = 0", text)
        self.assertIn("1:N", text)
        self.assertIn("nonexistent_table", text)

    def test_get_metric_definition_and_redlines_and_errors(self):
        metric_text, _ = execute_tool(
            "get_metric_definition",
            json.dumps({"query": "im_solve_rate"}),
            self.bundle,
        )
        self.assertIn("is_transfer_human", metric_text)

        clean_json, _ = execute_tool("check_sql_redlines", json.dumps({"sql": OK_SQL}), self.bundle)
        self.assertTrue(json.loads(clean_json)["passed"])

        bad_json, _ = execute_tool("check_sql_redlines", json.dumps({"sql": VIOLATING_SQL}), self.bundle)
        bad_payload = json.loads(bad_json)
        self.assertFalse(bad_payload["passed"])
        self.assertGreaterEqual(len(bad_payload["violations"]), 2)

        bad_args, _ = execute_tool("search_catalog", "{not-json", self.bundle)
        self.assertIn("JSON 解析失败", bad_args)

        unknown_tool, _ = execute_tool("drop_database", "{}", self.bundle)
        self.assertIn("未知工具", unknown_tool)

    def test_slim_agent_prompt_omits_full_columns(self):
        prompt = inspect_prompt(today=AS_OF, engine="agent")
        self.assertIn("元数据目录概览", prompt)
        self.assertIn("check_sql_redlines", prompt)
        self.assertNotIn("## 元数据表结构（tables.yaml）", prompt)

    def test_llm_complete_with_meta_handles_tools_and_null_content(self):
        captured = []

        def fake_urlopen(request, timeout=None):
            del timeout
            body = json.loads(request.data.decode("utf-8"))
            captured.append(body)
            if "tools" in body:
                resp = {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": None,
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_catalog",
                                            "arguments": '{"keyword": "IM"}',
                                        },
                                    }
                                ],
                            }
                        }
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20, "total_tokens": 70},
                }
            else:
                resp = {
                    "choices": [{"message": {"role": "assistant", "content": '{"status":"ok"}'}}],
                    "usage": {"prompt_tokens": 30, "completion_tokens": 10, "total_tokens": 40},
                }
            return _FakeHTTPResponse(json.dumps(resp).encode("utf-8"))

        old_env = {k: os.environ.get(k) for k in ("MODEL_BASE_URL", "MODEL_NAME", "MODEL_API_KEY")}
        try:
            os.environ["MODEL_BASE_URL"] = "https://example.invalid/v1"
            os.environ["MODEL_NAME"] = "mock-model"
            os.environ["MODEL_API_KEY"] = "sk-test"

            r1 = complete_with_meta(
                [{"role": "user", "content": "hi"}],
                tools=AGENT_TOOLS,
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(r1["content"], "")
            self.assertEqual(len(r1["tool_calls"]), 1)
            self.assertNotIn("response_format", captured[0])
            self.assertEqual(captured[0]["tool_choice"], "auto")

            r2 = complete_with_meta(
                [{"role": "user", "content": "hi"}],
                urlopen_fn=fake_urlopen,
            )
            self.assertEqual(r2["content"], '{"status":"ok"}')
            self.assertEqual(r2["tool_calls"], [])
            self.assertEqual(captured[1]["response_format"], {"type": "json_object"})
        finally:
            for k, v in old_env.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_agent_graph_parallel_tools_and_multi_turn(self):
        script = ScriptAgentModel(
            [
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_tbl",
                            "type": "function",
                            "function": {
                                "name": "get_table_details",
                                "arguments": json.dumps({"table_names": ["dwd_im_session"]}),
                            },
                        },
                        {
                            "id": "call_metric",
                            "type": "function",
                            "function": {
                                "name": "get_metric_definition",
                                "arguments": json.dumps({"query": "im_solve_rate"}),
                            },
                        },
                    ],
                },
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_check",
                            "type": "function",
                            "function": {
                                "name": "check_sql_redlines",
                                "arguments": json.dumps({"sql": OK_SQL}),
                            },
                        }
                    ],
                },
                {"content": ok_json(), "tool_calls": []},
            ]
        )
        result = generate_sql(
            "上个月各区域的 IM 解决率是多少？",
            today=AS_OF,
            bundle=self.bundle,
            engine="agent",
            agent_complete_fn=script,
        )
        self.assertEqual(result["engine"], "agent")
        self.assertEqual(result["tool_rounds"], 2)
        self.assertEqual(result["tool_calls_count"], 3)
        self.assertEqual(result["llm_calls"], 3)
        self.assertEqual(result["routed_tables"], ["dwd_im_session"])
        self.assertEqual(result["redline_alerts"], [])
        second_call_roles = [m["role"] for m in script.seen[1]["messages"]]
        self.assertEqual(second_call_roles.count("tool"), 2)

    def test_agent_max_tool_rounds_stops_loop_and_disables_tools(self):
        loop_call = [
            {
                "id": "call_loop",
                "type": "function",
                "function": {"name": "search_catalog", "arguments": '{"keyword": "IM"}'},
            }
        ]
        script = ScriptAgentModel(
            [
                {"content": "", "tool_calls": loop_call},
                {"content": "", "tool_calls": loop_call},
                {"content": ok_json(), "tool_calls": []},
            ]
        )
        result = generate_sql(
            "上个月各区域的 IM 解决率是多少？",
            today=AS_OF,
            bundle=self.bundle,
            engine="agent",
            max_tool_rounds=2,
            agent_complete_fn=script,
        )
        self.assertEqual(result["tool_rounds"], 2)
        self.assertTrue(script.seen[0]["has_tools"])
        self.assertTrue(script.seen[1]["has_tools"])
        self.assertFalse(script.seen[2]["has_tools"])

    def test_agent_clarify_unsupported_bot_turns_and_safety_net(self):
        # 1) Safety net catches violations even when agent skips check_sql_redlines
        safety_script = ScriptAgentModel(
            [
                {"content": ok_json(sql=VIOLATING_SQL), "tool_calls": []},
                {"content": ok_json(sql=OK_SQL), "tool_calls": []},
            ]
        )
        repaired = generate_sql(
            "修复验证",
            today=AS_OF,
            bundle=self.bundle,
            engine="agent",
            max_repair_rounds=1,
            agent_complete_fn=safety_script,
        )
        self.assertEqual(repaired["repair_rounds"], 1)
        self.assertEqual(repaired["redline_alerts"], [])
        self.assertFalse(safety_script.seen[1]["has_tools"])

        # 2) Clarify path
        clarify_script = ScriptAgentModel(
            [
                {
                    "content": json.dumps(
                        {
                            "status": "clarify",
                            "clarify_question": "请问你想查智能 IM 还是智能工单？",
                            "clarify_options": ["智能 IM 解决率", "智能工单 AI 解决率"],
                        },
                        ensure_ascii=False,
                    )
                },
                {"content": ok_json()},
            ]
        )
        clarified = generate_sql(
            "上个月解决率是多少？",
            today=AS_OF,
            clarify_fn=lambda _q: "智能 IM 解决率",
            bundle=self.bundle,
            engine="agent",
            agent_complete_fn=clarify_script,
        )
        self.assertEqual(clarified["clarification_rounds"], 1)

        # 3) Unsupported path keeps metrics
        refusal_script = ScriptAgentModel(
            [
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_s",
                            "type": "function",
                            "function": {"name": "search_catalog", "arguments": '{"keyword": "排班"}'},
                        }
                    ],
                },
                {
                    "content": json.dumps(
                        {
                            "status": "unsupported",
                            "reason": "缺少客服排班表",
                            "missing_tables": ["客服排班表"],
                            "missing_columns": [],
                        },
                        ensure_ascii=False,
                    )
                },
            ]
        )
        with self.assertRaises(UnsupportedRequest) as ctx:
            generate_sql(
                "查客服排班在线时长",
                today=AS_OF,
                bundle=self.bundle,
                engine="agent",
                agent_complete_fn=refusal_script,
            )
        self.assertEqual(ctx.exception.payload["tool_calls_count"], 1)
        self.assertEqual(ctx.exception.payload["llm_calls"], 2)

        # 4) Bot turns never store tool-call intermediate messages
        bot_script = ScriptAgentModel(
            [
                {
                    "content": "",
                    "tool_calls": [
                        {
                            "id": "call_t",
                            "type": "function",
                            "function": {
                                "name": "get_table_details",
                                "arguments": '{"table_names": ["dwd_im_session"]}',
                            },
                        }
                    ],
                },
                {"content": ok_json()},
            ]
        )
        final = invoke_sql_graph(
            {"mode": "bot", "incoming_text": "上个月各区域 IM 解决率"},
            bundle=self.bundle,
            today=AS_OF,
            engine="agent",
            agent_complete_fn=bot_script,
        )
        self.assertEqual([t["role"] for t in final["turns"]], ["user", "assistant"])
        self.assertNotIn("tool_calls", final["turns"][1])


if __name__ == "__main__":
    unittest.main()
