"""LangGraph owns generate, clarify, follow-up, and refusal. No model API key."""
import json
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sql_assistant.generator import generate_sql  # noqa: E402
from sql_assistant.graph import get_sql_graph, invoke_sql_graph  # noqa: E402
from sql_assistant.loader import load_bundle  # noqa: E402

AS_OF = date(2026, 12, 6)
OK_SQL = (
    "SELECT region FROM dwd_im_session "
    "WHERE user_msg_cnt > 0 AND dt >= '2026-11-01' AND dt < '2026-12-01' GROUP BY region"
)


def ok_reply(sql=OK_SQL, summary="按 dt 统计有效会话"):
    return json.dumps(
        {
            "status": "ok",
            "query_type": "metric",
            "tables_used": ["dwd_im_session"],
            "metrics_used": ["im_solve_rate"],
            "rule_summary": summary,
            "review_checklist": ["确认日期"],
            "sql": sql,
        },
        ensure_ascii=False,
    )


class ScriptModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        return self.replies.pop(0)


def node_names(state, script, *, mode="bot", clarify_fn=None, extra=None, max_repair_rounds=1):
    payload = {
        "mode": mode,
        "incoming_text": state.get("incoming_text", ""),
        "incoming_kind": state.get("incoming_kind", "text"),
        "turns": state.get("turns") or [],
        "pending_clarify": state.get("pending_clarify", False),
        "clarify_rounds": state.get("clarify_rounds", 0),
        "repair_rounds": 0,
        "max_repair_rounds": max_repair_rounds,
        "initial_redline_alerts": [],
        "routed_tables": [],
        "total_tables": 0,
        "trace_id": "",
        "llm_calls": 0,
        "latency_ms": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "last_sql": state.get("last_sql", ""),
        "last_question": state.get("last_question", ""),
    }
    if extra:
        payload.update(extra)
    graph = get_sql_graph()
    events = graph.stream(
        {
            "mode": payload["mode"],
            "incoming_text": payload["incoming_text"],
            "incoming_kind": payload["incoming_kind"],
            "question": "",
            "messages": [],
            "turns": payload["turns"],
            "pending_clarify": payload["pending_clarify"],
            "clarify_rounds": payload["clarify_rounds"],
            "repair_rounds": payload["repair_rounds"],
            "max_repair_rounds": payload["max_repair_rounds"],
            "initial_redline_alerts": payload["initial_redline_alerts"],
            "routed_tables": payload["routed_tables"],
            "total_tables": payload["total_tables"],
            "trace_id": payload["trace_id"],
            "llm_calls": payload["llm_calls"],
            "latency_ms": payload["latency_ms"],
            "prompt_tokens": payload["prompt_tokens"],
            "completion_tokens": payload["completion_tokens"],
            "total_tokens": payload["total_tokens"],
            "last_sql": payload["last_sql"],
            "last_question": payload["last_question"],
            "raw_reply": "",
            "status": "",
            "parsed": {},
            "outcome": {},
            "terminal": "",
            "reply_text": "",
            "error_message": "",
        },
        config={
            "configurable": {
                "bundle": load_bundle(),
                "today": AS_OF,
                "complete_fn": script,
                "clarify_fn": clarify_fn,
            }
        },
        stream_mode="updates",
    )
    names = []
    for event in events:
        names.extend(event.keys())
    return names


class LangGraphFlowTest(unittest.TestCase):
    def test_graph_contains_the_control_steps(self):
        nodes = set(get_sql_graph().get_graph().nodes)
        for name in (
            "prepare_turn",
            "call_model",
            "interpret_status",
            "scan_redlines",
            "repair_sql",
            "decide_clarify",
            "explain_unsupported",
            "reply",
        ):
            self.assertIn(name, nodes)

    def test_generate_scans_redlines_before_reply(self):
        script = ScriptModel([ok_reply()])
        final = invoke_sql_graph(
            {"mode": "bot", "incoming_text": "上个月各区域的 IM 解决率是多少？"},
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=script,
        )
        names = node_names(
            {"incoming_text": "上个月各区域的 IM 解决率是多少？"},
            ScriptModel([ok_reply()]),
        )
        self.assertEqual(final["terminal"], "ok")
        self.assertIn("im_solve_rate", final["reply_text"])
        self.assertIn("2026-12-06", final["reply_text"])
        self.assertIn("口径说明", final["reply_text"])
        self.assertEqual(final["outcome"]["redline_alerts"], [])
        self.assertEqual(
            names,
            ["prepare_turn", "call_model", "interpret_status", "scan_redlines", "reply"],
        )
        cli = generate_sql(
            "上个月各区域的 IM 解决率是多少？",
            today=AS_OF,
            bundle=load_bundle(),
            complete_fn=ScriptModel([ok_reply()]),
            clarify_fn=lambda _prompt: "",
        )
        self.assertEqual(cli["sql"], OK_SQL)
        self.assertEqual(cli["clarification_rounds"], 0)

    def test_clarify_then_answer_uses_the_same_graph_loop(self):
        script = ScriptModel(
            [
                json.dumps(
                    {
                        "status": "clarify",
                        "clarify_question": "你要看哪一种解决率？",
                        "clarify_options": ["智能 IM 解决率", "智能工单 AI 解决率"],
                    },
                    ensure_ascii=False,
                ),
                ok_reply(),
            ]
        )
        asked = invoke_sql_graph(
            {"mode": "bot", "incoming_text": "上个月的解决率是多少？"},
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=script,
        )
        self.assertEqual(asked["terminal"], "ask")
        self.assertEqual(
            asked["outcome"]["clarify_options"],
            ["智能 IM 解决率", "智能工单 AI 解决率"],
        )
        self.assertIn("打字", asked["reply_text"])
        answered = invoke_sql_graph(
            {
                "mode": "bot",
                "incoming_text": "智能 IM 解决率",
                "incoming_kind": "choice",
                "turns": asked["turns"],
                "pending_clarify": True,
                "clarify_rounds": asked["clarify_rounds"],
                "last_question": asked["last_question"],
            },
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=script,
        )
        self.assertEqual(answered["terminal"], "ok")
        self.assertIn("智能 IM 解决率", script.seen[1][-1]["content"])
        self.assertEqual(script.seen[1][-2]["role"], "assistant")

        answers = []

        def answer(prompt):
            answers.append(prompt)
            return "智能 IM 解决率"

        cli_script = ScriptModel(
            [
                json.dumps(
                    {"status": "clarify", "clarify_question": "哪一种？", "clarify_options": ["智能 IM 解决率"]},
                    ensure_ascii=False,
                ),
                ok_reply(),
            ]
        )
        cli_names = node_names(
            {"incoming_text": "上个月的解决率是多少？"},
            cli_script,
            mode="cli",
            clarify_fn=answer,
        )
        self.assertEqual(answers, ["哪一种？ "])
        self.assertEqual(cli_names.count("call_model"), 2)
        self.assertEqual(cli_names.count("decide_clarify"), 1)
        self.assertIn("scan_redlines", cli_names)
        self.assertNotIn("explain_unsupported", cli_names)

    def test_followup_edits_the_previous_sql(self):
        script = ScriptModel([ok_reply(), ok_reply(summary="改成按周")])
        first = invoke_sql_graph(
            {"mode": "bot", "incoming_text": "上个月各区域的 IM 解决率是多少？"},
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=script,
        )
        second = invoke_sql_graph(
            {
                "mode": "bot",
                "incoming_text": "改成按周看",
                "turns": first["turns"],
                "last_sql": first["last_sql"],
                "last_question": first["last_question"],
            },
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=script,
        )
        followup = script.seen[1][-1]["content"]
        self.assertIn("上一轮 SQL", followup)
        self.assertIn("改成按周看", followup)
        self.assertIn("dwd_im_session", followup)
        self.assertEqual(second["terminal"], "ok")
        self.assertNotIn("explain_unsupported", node_names(
            {
                "incoming_text": "改成按周看",
                "turns": first["turns"],
                "last_sql": first["last_sql"],
                "last_question": first["last_question"],
            },
            ScriptModel([ok_reply(summary="改成按周")]),
        ))

    def test_unsupported_explains_missing_metadata(self):
        script = ScriptModel(
            [
                json.dumps(
                    {
                        "status": "unsupported",
                        "reason": "没有客服排班表",
                        "missing_tables": ["客服排班表"],
                        "missing_columns": ["online_seconds"],
                    },
                    ensure_ascii=False,
                )
            ]
        )
        final = invoke_sql_graph(
            {"mode": "bot", "incoming_text": "统计客服排班在线工时"},
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=script,
        )
        names = node_names(
            {"incoming_text": "统计客服排班在线工时"},
            ScriptModel(
                [
                    json.dumps(
                        {
                            "status": "unsupported",
                            "reason": "没有客服排班表",
                            "missing_tables": ["客服排班表"],
                            "missing_columns": ["online_seconds"],
                        },
                        ensure_ascii=False,
                    )
                ]
            ),
        )
        self.assertEqual(final["terminal"], "unsupported")
        self.assertIn("客服排班表", final["reply_text"])
        self.assertIn("online_seconds", final["reply_text"])
        self.assertIn("manage_meta", final["reply_text"])
        self.assertNotIn("未能生成 SQL", final["reply_text"])
        self.assertIn("explain_unsupported", names)
        self.assertNotIn("scan_redlines", names)
        with self.assertRaises(Exception) as caught:
            generate_sql(
                "统计客服排班在线工时",
                today=AS_OF,
                bundle=load_bundle(),
                complete_fn=ScriptModel(
                    [
                        json.dumps(
                            {
                                "status": "unsupported",
                                "reason": "没有客服排班表",
                                "missing_tables": ["客服排班表"],
                            },
                            ensure_ascii=False,
                        )
                    ]
                ),
                clarify_fn=lambda _prompt: "",
            )
        self.assertIn("客服排班表", str(caught.exception))

    def test_repair_sql_loop_fixes_once_and_stops_at_budget(self):
        bad_sql = "SELECT COUNT(*) AS cnt FROM dwd_return_apply"
        fixed_sql = "SELECT COUNT(*) AS cnt FROM dwd_return_apply WHERE delete_flag = 0"
        script = ScriptModel([ok_reply(sql=bad_sql, summary="初稿漏过滤"), ok_reply(sql=fixed_sql, summary="已修复")])
        names = node_names(
            {"incoming_text": "统计退货申请单量"},
            script,
            max_repair_rounds=1,
        )
        self.assertEqual(
            names,
            [
                "prepare_turn",
                "call_model",
                "interpret_status",
                "scan_redlines",
                "repair_sql",
                "call_model",
                "interpret_status",
                "scan_redlines",
                "reply",
            ],
        )
        self.assertIn("delete_flag = 0", script.seen[1][-1]["content"])

        exhausted = invoke_sql_graph(
            {"mode": "bot", "incoming_text": "统计退货申请单量"},
            bundle=load_bundle(),
            today=AS_OF,
            complete_fn=ScriptModel([ok_reply(sql=bad_sql), ok_reply(sql=bad_sql)]),
            max_repair_rounds=1,
        )
        self.assertEqual(exhausted["terminal"], "ok")
        self.assertEqual(exhausted["repair_rounds"], 1)
        self.assertTrue(exhausted["outcome"]["redline_alerts"])
        self.assertEqual(exhausted["llm_calls"], 2)


if __name__ == "__main__":
    unittest.main()
