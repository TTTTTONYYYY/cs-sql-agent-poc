"""Offline checks for execution grading, dialect translation, and CLI defaults."""
import inspect
import sqlite3
import sys
import unittest
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from eval.run_eval import check_execution_grader, check_grading_policy, check_p1_defaults  # noqa: E402
from sql_assistant.dates import previous_month, previous_week  # noqa: E402
from sql_assistant.dialect import hive_to_sqlite  # noqa: E402


class EvalAndDefaultsTest(unittest.TestCase):
    def test_relative_dates_match_the_eval_anchor(self):
        anchor = date(2026, 12, 6)
        self.assertEqual(previous_month(anchor), (date(2026, 11, 1), date(2026, 12, 1)))
        self.assertEqual(previous_week(anchor), (date(2026, 11, 23), date(2026, 11, 30)))
        week_sql = (ROOT / "eval" / "gold" / "S09.sql").read_text(encoding="utf-8")
        self.assertIn("2026-11-23", week_sql)
        self.assertIn("2026-11-30", week_sql)

    def test_unix_timestamp_difference_is_preserved(self):
        sql = hive_to_sqlite(
            "SELECT (UNIX_TIMESTAMP('2026-11-01 02:00:00') - UNIX_TIMESTAMP('2026-11-01 00:00:00')) / 3600.0 AS hours"
        )
        self.assertNotIn("UNIX_TIMESTAMP", sql.upper())
        value = sqlite3.connect(":memory:").execute(sql).fetchone()[0]
        self.assertAlmostEqual(value, 2.0, places=6)

    def test_execution_grader_and_policy(self):
        check_execution_grader()
        check_grading_policy()

    def test_as_of_defaults_to_today(self):
        check_p1_defaults()

    def test_card_frames_reach_the_event_handler(self):
        from sql_assistant.bot.feishu_transport import install_card_callback_support
        import lark_oapi.ws.client as ws_client

        install_card_callback_support()
        source = inspect.getsource(ws_client.Client._handle_data_frame)
        self.assertIn("MessageType.CARD", source)
        self.assertIn("_do_without_validation", source)
        self.assertNotIn("message_type == MessageType.CARD:\n                return", source)


if __name__ == "__main__":
    unittest.main()
