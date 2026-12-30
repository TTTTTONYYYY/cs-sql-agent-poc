"""Start the Feishu bot, or simulate a conversation without credentials."""
import argparse
import os
import sys
from datetime import date

from ..feedback import default_feedback_store
from ..llm import load_dotenv
from ..loader import ROOT
from ..telemetry import default_trace_store
from .handler import BotHandler
from .session import SessionStore


def main(argv=None):
    parser = argparse.ArgumentParser(description="客服与售后取数飞书机器人（长连接，不需要公网回调地址）")
    parser.add_argument("--simulate", action="store_true", help="在终端模拟会话，不连接飞书")
    parser.add_argument("--as-of", type=date.fromisoformat, default=None, help="业务基准日，默认今天")
    args = parser.parse_args(argv)
    as_of = args.as_of or date.today()
    if args.simulate:
        return run_simulate(as_of)
    return run_feishu(as_of)


def run_simulate(as_of):
    handler = BotHandler(today=as_of, store=SessionStore())
    print(f"终端模拟会话，业务基准日 {as_of}。输入「退出」结束。点选在这里用打字代替。")
    session_key = "simulate:local"
    while True:
        try:
            text = input("\n你 > ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if text in ("退出", "quit", "exit"):
            return 0
        outgoing = handler.handle_text(session_key, text)
        print("\n" + outgoing.text)


def run_feishu(as_of):
    load_dotenv()
    app_id = os.environ.get("FEISHU_APP_ID", "").strip()
    app_secret = os.environ.get("FEISHU_APP_SECRET", "").strip()
    if not app_id or not app_secret:
        print("缺少 FEISHU_APP_ID 或 FEISHU_APP_SECRET。请按 docs/飞书机器人配置.md 写入 .env，不要把密钥提交到仓库。", file=sys.stderr)
        return 2
    handler = BotHandler(
        today=as_of,
        store=SessionStore(ROOT / "data" / "feishu_sessions"),
        feedback_store=default_feedback_store(),
        trace_store=default_trace_store(),
    )
    from .feishu_transport import serve

    print(f"飞书机器人长连接启动，业务基准日 {as_of}。按 Ctrl+C 结束。")
    try:
        serve(app_id, app_secret, handler)
    except KeyboardInterrupt:
        print()
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
