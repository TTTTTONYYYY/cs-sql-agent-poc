"""Conversation flows without Feishu credentials."""
import json
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from sql_assistant.bot.feishu_events import handle_feishu_event, parse_text_content  # noqa: E402
from sql_assistant.bot.handler import BotHandler  # noqa: E402
from sql_assistant.bot.session import SessionStore  # noqa: E402
from sql_assistant.loader import load_bundle  # noqa: E402

AS_OF = date(2026, 12, 6)
OK_SQL = """
SELECT region,
    SUM(CASE WHEN user_msg_cnt > 0 AND is_transfer_human = 0 THEN 1 ELSE 0 END) * 1.0
        / NULLIF(SUM(CASE WHEN user_msg_cnt > 0 THEN 1 ELSE 0 END), 0) AS im_solve_rate
FROM dwd_im_session
WHERE dt >= '2026-11-01' AND dt < '2026-12-01'
GROUP BY region
"""


class ScriptModel:
    def __init__(self, replies):
        self.replies = list(replies)
        self.seen = []

    def __call__(self, messages):
        self.seen.append(messages)
        if not self.replies:
            raise AssertionError("模型脚本没有更多回复")
        return self.replies.pop(0)


def ok_payload(sql=OK_SQL, summary="按 dt 统计有效会话的 IM 解决率"):
    return json.dumps(
        {
            "status": "ok",
            "query_type": "metric",
            "tables_used": ["dwd_im_session"],
            "metrics_used": ["im_solve_rate"],
            "rule_summary": summary,
            "review_checklist": ["确认日期是左闭右开"],
            "sql": sql,
        },
        ensure_ascii=False,
    )


def handler(script, store=None, feedback_store=None, trace_store=None, max_repair_rounds=1):
    return BotHandler(
        bundle=load_bundle(),
        today=AS_OF,
        store=store or SessionStore(),
        complete_fn=script,
        feedback_store=feedback_store,
        trace_store=trace_store,
        max_repair_rounds=max_repair_rounds,
    )


class BotHandlerTest(unittest.TestCase):
    def test_normal_generation_includes_review_material(self):
        script = ScriptModel([ok_payload()])
        outgoing = handler(script).handle_text("c1:u1", "上个月各区域的 IM 解决率是多少？")
        self.assertEqual(outgoing.kind, "ok")
        self.assertIn("口径说明", outgoing.text)
        self.assertIn("im_solve_rate", outgoing.text)
        self.assertIn("复核清单", outgoing.text)
        self.assertIn("智能 IM 解决率", outgoing.text)
        self.assertIn("2026-12-06", outgoing.text)
        self.assertIn("取数结果", outgoing.card["header"]["title"]["content"])

    def test_clarify_click_and_typed_answer(self):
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
                ok_payload(),
            ]
        )
        bot = handler(script)
        asked = handle_feishu_event(
            bot,
            {
                "type": "message",
                "chat_id": "oc_1",
                "user_id": "ou_1",
                "text": "上个月的解决率是多少？",
                "message_id": "m1",
                "sender_type": "user",
            },
        )
        self.assertEqual(asked.kind, "clarify")
        labels = [item["text"]["content"] for item in asked.card["elements"][-1]["actions"]]
        self.assertEqual(labels, ["智能 IM 解决率", "智能工单 AI 解决率"])
        self.assertIn("打字", asked.text)

        chosen = handle_feishu_event(
            bot,
            {
                "type": "card",
                "chat_id": "oc_1",
                "user_id": "ou_1",
                "choice": "智能 IM 解决率",
                "message_id": "m2",
                "sender_type": "user",
            },
        )
        self.assertEqual(chosen.kind, "ok")
        self.assertIn("智能 IM 解决率", script.seen[1][-1]["content"])
        self.assertEqual(script.seen[1][-2]["role"], "assistant")

    def test_typed_answer_and_fallback_options(self):
        script = ScriptModel(
            [
                json.dumps({"status": "clarify", "clarify_question": "解决率指哪一个？"}, ensure_ascii=False),
                ok_payload(summary="智能工单 AI 解决率"),
            ]
        )
        bot = handler(script)
        asked = bot.handle_text("c:u", "上个月的解决率是多少？")
        labels = [item["text"]["content"] for item in asked.card["elements"][-1]["actions"]]
        self.assertIn("智能 IM 解决率", labels)
        self.assertIn("智能工单 AI 解决率", labels)
        answered = bot.handle_text("c:u", "智能工单 AI 解决率")
        self.assertEqual(answered.kind, "ok")
        self.assertNotIn("上一轮 SQL", script.seen[1][-1]["content"])
        self.assertIn("智能工单 AI 解决率", script.seen[1][-1]["content"])

    def test_followup_keeps_previous_sql_and_new_question_resets(self):
        script = ScriptModel(
            [
                ok_payload(),
                ok_payload(sql="SELECT region FROM dwd_im_session WHERE user_msg_cnt > 0 GROUP BY region", summary="按周"),
                ok_payload(summary="新问题"),
            ]
        )
        bot = handler(script)
        first = bot.handle_text("c:u", "上个月各区域的 IM 解决率是多少？")
        self.assertEqual(first.kind, "ok")
        revised = bot.handle_text("c:u", "改成按周看")
        self.assertEqual(revised.kind, "ok")
        followup = script.seen[1][-1]["content"]
        self.assertIn("上一轮 SQL", followup)
        self.assertIn("改成按周看", followup)
        self.assertIn("dwd_im_session", followup)
        bot.handle_text("c:u", "统计 2026 年 11 月海外 IM 请求量")
        self.assertNotIn("上一轮 SQL", script.seen[2][-1]["content"])

    def test_followup_survives_a_new_store(self):
        script = ScriptModel([ok_payload(), ok_payload(summary="只看海外")])
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(tmp)
            handler(script, store).handle_text("oc:ou", "上个月各区域的 IM 解决率是多少？")
            reloaded = handler(script, SessionStore(tmp))
            reloaded.handle_text("oc:ou", "只看海外")
        self.assertIn("上一轮 SQL", script.seen[1][-1]["content"])
        self.assertIn("只看海外", script.seen[1][-1]["content"])

    def test_refusal_explains_what_to_configure(self):
        script = ScriptModel(
            [
                json.dumps(
                    {
                        "status": "unsupported",
                        "reason": "元数据没有客服排班表，也没有在线时长字段",
                        "missing_tables": ["客服排班表"],
                        "missing_columns": ["online_seconds"],
                    },
                    ensure_ascii=False,
                )
            ]
        )
        outgoing = handler(script).handle_text("c:u", "统计上个月客服排班的在线工时")
        self.assertEqual(outgoing.kind, "unsupported")
        self.assertIn("客服排班表", outgoing.text)
        self.assertIn("online_seconds", outgoing.text)
        self.assertIn("manage_meta", outgoing.text)
        self.assertNotIn("未能生成 SQL", outgoing.text)
        self.assertEqual(outgoing.card["header"]["template"], "red")

    def test_redline_excerpt_is_attached_to_the_sql(self):
        script = ScriptModel(
            [
                ok_payload(
                    sql="SELECT COUNT(*) AS cnt FROM dwd_return_apply",
                    summary="退货申请单量",
                )
            ]
        )
        outgoing = handler(script, max_repair_rounds=0).handle_text("c:u", "数一下退货申请")
        self.assertIn("delete_flag = 0", outgoing.text)
        self.assertIn("dwd_return_apply", outgoing.text)
        self.assertIn("SELECT COUNT(*) AS cnt FROM dwd_return_apply", outgoing.text)

    def test_auto_repair_fixes_redline_and_adds_audit_note(self):
        script = ScriptModel(
            [
                ok_payload(
                    sql="SELECT COUNT(*) AS cnt FROM dwd_return_apply",
                    summary="退货申请单量",
                ),
                ok_payload(
                    sql="SELECT COUNT(*) AS cnt FROM dwd_return_apply WHERE delete_flag = 0",
                    summary="退货申请单量",
                ),
            ]
        )
        outgoing = handler(script, max_repair_rounds=1).handle_text("c:u", "数一下退货申请")
        self.assertEqual(outgoing.kind, "ok")
        self.assertEqual(len(script.seen), 2)
        self.assertIn("自动复检修复", outgoing.text)
        self.assertIn("delete_flag = 0", outgoing.text)

    def test_auto_repair_exhausts_budget_and_warns(self):
        script = ScriptModel(
            [
                ok_payload(sql="SELECT COUNT(*) AS cnt FROM dwd_return_apply", summary="退货"),
                ok_payload(sql="SELECT COUNT(*) AS cnt FROM dwd_return_apply", summary="退货"),
            ]
        )
        outgoing = handler(script, max_repair_rounds=1).handle_text("c:u", "数一下退货申请")
        self.assertEqual(outgoing.kind, "ok")
        self.assertEqual(len(script.seen), 2)
        self.assertIn("已自动尝试修正 1 次", outgoing.text)
        self.assertIn("delete_flag = 0", outgoing.text)

    def test_feedback_buttons_and_correction_capture(self):
        from sql_assistant.feedback import FeedbackStore

        script = ScriptModel([ok_payload()])
        fb_store = FeedbackStore()
        bot = handler(script, feedback_store=fb_store)
        outgoing = bot.handle_text("oc:ou", "上个月各区域的 IM 解决率是多少？")
        self.assertEqual(outgoing.kind, "ok")
        actions = outgoing.card["elements"][-1]["actions"]
        self.assertEqual([a["text"]["content"] for a in actions], ["👍 准确可用", "👎 有误/待修正"])
        trace_id = actions[0]["value"]["trace_id"]
        self.assertTrue(trace_id)

        up_resp = handle_feishu_event(
            bot,
            {
                "type": "card",
                "chat_id": "oc",
                "user_id": "ou",
                "feedback": "up",
                "trace_id": trace_id,
                "message_id": "card_msg_1",
                "sender_type": "user",
            },
        )
        self.assertEqual(up_resp.kind, "feedback")
        # Duplicate retry with same message_id and rating is skipped
        dup_resp = handle_feishu_event(
            bot,
            {
                "type": "card",
                "chat_id": "oc",
                "user_id": "ou",
                "feedback": "up",
                "trace_id": trace_id,
                "message_id": "card_msg_1",
                "sender_type": "user",
            },
        )
        self.assertTrue(dup_resp.skip)

        down_resp = handle_feishu_event(
            bot,
            {
                "type": "card",
                "chat_id": "oc",
                "user_id": "ou",
                "feedback": "down",
                "trace_id": trace_id,
                "message_id": "card_msg_1",
                "sender_type": "user",
            },
        )
        self.assertEqual(down_resp.kind, "feedback")
        self.assertIn("修正：", down_resp.text)

        corr_resp = bot.handle_text("oc:ou", "修正：应该按渠道拆开\n```sql\nSELECT region, channel_code FROM dwd_im_session\n```")
        self.assertEqual(corr_resp.kind, "feedback")
        self.assertEqual(len(script.seen), 1)
        stats = fb_store.stats()
        self.assertEqual(stats["down"], 1)
        self.assertEqual(stats["corrected_count"], 1)

    def test_duplicate_and_bot_messages_are_skipped(self):
        script = ScriptModel([ok_payload()])
        bot = handler(script)
        event = {
            "type": "message",
            "chat_id": "oc",
            "user_id": "ou",
            "text": "上个月各区域的 IM 解决率是多少？",
            "message_id": "same",
            "sender_type": "user",
        }
        self.assertEqual(handle_feishu_event(bot, event).kind, "ok")
        self.assertTrue(handle_feishu_event(bot, event).skip)
        skipped = handle_feishu_event(bot, {**event, "message_id": "other", "sender_type": "app"})
        self.assertTrue(skipped.skip)
        self.assertEqual(len(script.seen), 1)

    def test_parse_text_strips_mentions(self):
        self.assertEqual(parse_text_content("text", json.dumps({"text": "@_user_1 只看海外"})), "只看海外")
        self.assertIsNone(parse_text_content("image", "{}"))


if __name__ == "__main__":
    unittest.main()
