"""LangGraph flow for one SQL request.

The graph decides the next step. Command-line and Feishu both call it:

prepare the user turn -> call the model -> read ok / clarify / unsupported
-> scan redlines when SQL was produced -> reply, or ask the user again.
"""
from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from .conversation import CLARIFY_LIMIT_MESSAGE, clarification_options, is_followup, wrap_followup
from .generator import finalize_ok_outcome, format_unsupported, parse_model_status
from .llm import complete as default_complete
from .loader import build_system_prompt


class SqlState(TypedDict):
    mode: str
    incoming_text: str
    incoming_kind: str
    question: str
    messages: list
    turns: list
    pending_clarify: bool
    clarify_rounds: int
    last_sql: str
    last_question: str
    raw_reply: str
    status: str
    parsed: dict
    outcome: dict
    terminal: str
    reply_text: str
    error_message: str


def _configurable(config):
    if not config:
        return {}
    return config.get("configurable") or {}


def prepare_turn(state: SqlState, config):
    """Turn the latest user text into the message list the model should see."""
    settings = _configurable(config)
    bundle = settings["bundle"]
    today = settings["today"]
    mode = state.get("mode") or "cli"
    incoming = (state.get("incoming_text") or "").strip()
    if mode == "cli":
        messages = [
            {"role": "system", "content": build_system_prompt(today=today, bundle=bundle)},
            {"role": "user", "content": incoming},
        ]
        return {
            "messages": messages,
            "question": incoming,
            "clarify_rounds": 0,
            "pending_clarify": False,
        }

    turns = list(state.get("turns") or [])
    last_sql = state.get("last_sql") or ""
    last_question = state.get("last_question") or ""
    pending = bool(state.get("pending_clarify"))
    rounds = int(state.get("clarify_rounds") or 0)
    answering = state.get("incoming_kind") == "choice" or pending
    if answering:
        user_content = incoming
        question = last_question or incoming
        pending = False
    elif last_sql and is_followup(incoming):
        user_content = wrap_followup(last_sql, incoming)
        question = incoming
        last_question = incoming
        rounds = 0
    else:
        turns = []
        last_sql = ""
        rounds = 0
        pending = False
        user_content = incoming
        question = incoming
        last_question = incoming
    turns = turns + [{"role": "user", "content": user_content}]
    messages = [
        {"role": "system", "content": build_system_prompt(today=today, bundle=bundle)},
        *turns,
    ]
    return {
        "turns": turns,
        "messages": messages,
        "question": question,
        "last_question": last_question,
        "last_sql": last_sql,
        "pending_clarify": pending,
        "clarify_rounds": rounds,
    }


def call_model(state: SqlState, config):
    settings = _configurable(config)
    complete_fn = settings.get("complete_fn") or default_complete
    return {"raw_reply": complete_fn(state["messages"])}


def interpret_status(state: SqlState, config):
    parsed = parse_model_status(state.get("raw_reply") or "")
    assistant = {"role": "assistant", "content": state.get("raw_reply") or ""}
    messages = list(state.get("messages") or []) + [assistant]
    update = {"parsed": parsed, "status": parsed["status"], "messages": messages}
    if (state.get("mode") or "cli") == "bot":
        update["turns"] = list(state.get("turns") or []) + [assistant]
    return update


def route_status(state: SqlState):
    return state.get("status") or "unsupported"


def scan_redlines(state: SqlState, config):
    bundle = _configurable(config)["bundle"]
    outcome = finalize_ok_outcome(state["parsed"], bundle, state.get("question") or "")
    return {
        "outcome": outcome,
        "terminal": "ok",
        "last_sql": outcome["sql"],
        "pending_clarify": False,
    }


def decide_clarify(state: SqlState, config):
    """Ask a clarifying question, or go back to the model after the user answers."""
    settings = _configurable(config)
    parsed = state.get("parsed") or {}
    question = parsed.get("clarify_question") or ""
    mode = state.get("mode") or "cli"
    rounds = int(state.get("clarify_rounds") or 0)
    if mode == "cli":
        if rounds >= 2:
            return {
                "terminal": "limit",
                "error_message": f"经多轮澄清仍存在歧义：{question}",
            }
        clarify_fn = settings.get("clarify_fn")
        if clarify_fn is None:
            raise RuntimeError("命令行澄清缺少 clarify_fn")
        answer = str(clarify_fn(question + " "))
        messages = list(state.get("messages") or []) + [{"role": "user", "content": answer}]
        return {
            "terminal": "continue",
            "messages": messages,
            "clarify_rounds": rounds + 1,
        }

    new_rounds = rounds + 1
    if new_rounds > 2:
        return {
            "terminal": "limit",
            "error_message": CLARIFY_LIMIT_MESSAGE,
            "pending_clarify": False,
            "clarify_rounds": new_rounds,
            "turns": [],
        }
    bundle = settings["bundle"]
    options = clarification_options(
        state.get("question") or "",
        question,
        parsed.get("clarify_options") or [],
        bundle.get("metrics") or [],
    )
    outcome = {
        "status": "clarify",
        "clarify_question": question,
        "clarify_options": options,
    }
    return {
        "terminal": "ask",
        "outcome": outcome,
        "pending_clarify": True,
        "clarify_rounds": new_rounds,
    }


def route_after_clarify(state: SqlState):
    if state.get("terminal") == "continue":
        return "call_model"
    return "reply"


def explain_unsupported(state: SqlState, config):
    parsed = state.get("parsed") or {}
    outcome = {
        "status": "unsupported",
        "reason": parsed.get("reason") or "",
        "missing_tables": list(parsed.get("missing_tables") or []),
        "missing_columns": list(parsed.get("missing_columns") or []),
        "how_to_fix": parsed.get("how_to_fix") or "",
    }
    outcome["text"] = format_unsupported(outcome)
    return {
        "outcome": outcome,
        "terminal": "unsupported",
        "pending_clarify": False,
    }


def reply(state: SqlState, config):
    """Write the user-facing text. Feishu only wraps this text in a card."""
    from .bot.render import render_clarify, render_ok

    terminal = state.get("terminal") or ""
    outcome = state.get("outcome") or {}
    mode = state.get("mode") or "cli"
    if terminal == "ok" and mode == "bot":
        return {"reply_text": render_ok(outcome)}
    if terminal == "unsupported":
        return {"reply_text": outcome.get("text") or format_unsupported(outcome)}
    if terminal == "ask":
        return {"reply_text": render_clarify(outcome.get("clarify_question") or "", outcome.get("clarify_options") or [])}
    if terminal == "limit":
        return {"reply_text": state.get("error_message") or CLARIFY_LIMIT_MESSAGE}
    return {"reply_text": state.get("reply_text") or ""}


def build_sql_graph():
    graph = StateGraph(SqlState)
    graph.add_node("prepare_turn", prepare_turn)
    graph.add_node("call_model", call_model)
    graph.add_node("interpret_status", interpret_status)
    graph.add_node("scan_redlines", scan_redlines)
    graph.add_node("decide_clarify", decide_clarify)
    graph.add_node("explain_unsupported", explain_unsupported)
    graph.add_node("reply", reply)

    graph.add_edge(START, "prepare_turn")
    graph.add_edge("prepare_turn", "call_model")
    graph.add_edge("call_model", "interpret_status")
    graph.add_conditional_edges(
        "interpret_status",
        route_status,
        {
            "ok": "scan_redlines",
            "clarify": "decide_clarify",
            "unsupported": "explain_unsupported",
        },
    )
    graph.add_edge("scan_redlines", "reply")
    graph.add_edge("explain_unsupported", "reply")
    graph.add_conditional_edges(
        "decide_clarify",
        route_after_clarify,
        {"call_model": "call_model", "reply": "reply"},
    )
    graph.add_edge("reply", END)
    return graph.compile()


_GRAPH = None


def get_sql_graph():
    global _GRAPH
    if _GRAPH is None:
        _GRAPH = build_sql_graph()
    return _GRAPH


def invoke_sql_graph(state, *, bundle, today, complete_fn=None, clarify_fn=None):
    """Run the graph until it replies, refuses, or is waiting for the user."""
    initial = {
        "mode": "cli",
        "incoming_text": "",
        "incoming_kind": "text",
        "question": "",
        "messages": [],
        "turns": [],
        "pending_clarify": False,
        "clarify_rounds": 0,
        "last_sql": "",
        "last_question": "",
        "raw_reply": "",
        "status": "",
        "parsed": {},
        "outcome": {},
        "terminal": "",
        "reply_text": "",
        "error_message": "",
    }
    initial.update(state or {})
    return get_sql_graph().invoke(
        initial,
        config={
            "configurable": {
                "bundle": bundle,
                "today": today,
                "complete_fn": complete_fn or default_complete,
                "clarify_fn": clarify_fn,
            }
        },
    )
