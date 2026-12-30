"""LangGraph flow for one SQL request.

The graph decides the next step. Command-line and Feishu both call it:

prepare the user turn -> call the model -> read ok / clarify / unsupported
-> scan redlines when SQL was produced -> bounded repair loop if needed -> reply.
"""
import os
import uuid

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from .conversation import CLARIFY_LIMIT_MESSAGE, clarification_options, is_followup, wrap_followup
from .generator import finalize_ok_outcome, format_unsupported, parse_model_status
from .llm import clear_last_call_meta, complete as default_complete, complete_turn as default_complete_turn, get_last_call_meta
from .loader import build_agent_system_prompt, build_system_prompt
from .retriever import select_context
from .tools import AGENT_TOOLS, execute_tool


class SqlState(TypedDict):
    engine: str
    mode: str
    incoming_text: str
    incoming_kind: str
    question: str
    messages: list
    turns: list
    pending_clarify: bool
    clarify_rounds: int
    repair_rounds: int
    max_repair_rounds: int
    pending_tool_calls: list
    tool_rounds: int
    max_tool_rounds: int
    tool_calls_count: int
    tool_trace: list
    initial_redline_alerts: list
    routed_tables: list
    total_tables: int
    trace_id: str
    llm_calls: int
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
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


def _default_max_repair_rounds():
    raw = os.environ.get("MAX_REPAIR_ROUNDS")
    if raw is None or not str(raw).strip():
        return 1
    try:
        return max(0, int(str(raw).strip()))
    except ValueError:
        return 1


def prepare_turn(state: SqlState, config):
    """Turn the latest user text into the message list the model should see."""
    settings = _configurable(config)
    bundle = settings["bundle"]
    today = settings["today"]
    route_threshold = int(settings.get("route_threshold", 8))
    max_tables = int(settings.get("max_tables", 6))
    force_route = bool(settings.get("force_route", False))
    trace_id = state.get("trace_id") or uuid.uuid4().hex[:12]

    mode = state.get("mode") or "cli"
    engine = (state.get("engine") or settings.get("engine") or "workflow").strip().lower()
    if engine not in ("workflow", "agent"):
        engine = "workflow"
    incoming = (state.get("incoming_text") or "").strip()
    if mode == "cli":
        if engine == "agent":
            system_prompt = build_agent_system_prompt(today=today, bundle=bundle)
            routed_tables = []
            total_tables = len((bundle or {}).get("tables") or {})
        else:
            routed = select_context(
                incoming,
                bundle,
                route_threshold=route_threshold,
                max_tables=max_tables,
                force_route=force_route,
            )
            system_prompt = build_system_prompt(
                today=today,
                bundle=bundle,
                query=incoming,
                route_threshold=route_threshold,
                max_tables=max_tables,
                force_route=force_route,
            )
            routed_tables = routed["selected_tables"]
            total_tables = routed["total_tables"]
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": incoming},
        ]
        return {
            "engine": engine,
            "trace_id": trace_id,
            "messages": messages,
            "question": incoming,
            "clarify_rounds": 0,
            "repair_rounds": 0,
            "pending_tool_calls": [],
            "tool_rounds": 0,
            "tool_calls_count": 0,
            "tool_trace": [],
            "initial_redline_alerts": [],
            "routed_tables": routed_tables,
            "total_tables": total_tables,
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

    history_text = "\n".join(
        str(item.get("content") or "")
        for item in turns
        if isinstance(item, dict) and item.get("role") == "user"
    )
    if engine == "agent":
        system_prompt = build_agent_system_prompt(today=today, bundle=bundle)
        routed_tables = []
        total_tables = len((bundle or {}).get("tables") or {})
    else:
        routed = select_context(
            question,
            bundle,
            route_threshold=route_threshold,
            max_tables=max_tables,
            force_route=force_route,
            history_text=history_text,
        )
        system_prompt = build_system_prompt(
            today=today,
            bundle=bundle,
            query=question,
            history_text=history_text,
            route_threshold=route_threshold,
            max_tables=max_tables,
            force_route=force_route,
        )
        routed_tables = routed["selected_tables"]
        total_tables = routed["total_tables"]
    turns = turns + [{"role": "user", "content": user_content}]
    messages = [
        {"role": "system", "content": system_prompt},
        *turns,
    ]
    return {
        "engine": engine,
        "trace_id": trace_id,
        "turns": turns,
        "messages": messages,
        "question": question,
        "last_question": last_question,
        "last_sql": last_sql,
        "pending_clarify": pending,
        "clarify_rounds": rounds,
        "repair_rounds": 0,
        "pending_tool_calls": [],
        "tool_rounds": 0,
        "tool_calls_count": 0,
        "tool_trace": [],
        "initial_redline_alerts": [],
        "routed_tables": routed_tables,
        "total_tables": total_tables,
    }


def _truncate_args(raw_args):
    text = str(raw_args or "").strip()
    return text if len(text) <= 200 else text[:197] + "..."


def call_model(state: SqlState, config):
    settings = _configurable(config)
    engine = state.get("engine") or "workflow"
    clear_last_call_meta()

    if engine == "agent":
        agent_complete_fn = settings.get("agent_complete_fn") or default_complete_turn
        tool_rounds = int(state.get("tool_rounds") or 0)
        max_tool_rounds = int(state.get("max_tool_rounds") or 6)
        repair_rounds = int(state.get("repair_rounds") or 0)
        allow_tools = tool_rounds < max_tool_rounds and repair_rounds == 0
        resp = agent_complete_fn(
            state["messages"],
            tools=AGENT_TOOLS if allow_tools else None,
            tool_choice="auto" if allow_tools else None,
        )
        meta = get_last_call_meta()
        if isinstance(resp, dict):
            content = resp.get("content") or ""
            tool_calls = list(resp.get("tool_calls") or []) if allow_tools else []
            latency_ms = int(resp.get("latency_ms") or meta.get("latency_ms") or 0)
            prompt_tokens = int(resp.get("prompt_tokens") or meta.get("prompt_tokens") or 0)
            completion_tokens = int(resp.get("completion_tokens") or meta.get("completion_tokens") or 0)
            total_tokens = int(resp.get("total_tokens") or meta.get("total_tokens") or 0)
        else:
            content = str(resp or "")
            tool_calls = []
            latency_ms = int(meta.get("latency_ms") or 0)
            prompt_tokens = int(meta.get("prompt_tokens") or 0)
            completion_tokens = int(meta.get("completion_tokens") or 0)
            total_tokens = int(meta.get("total_tokens") or 0)

        update = {
            "llm_calls": int(state.get("llm_calls") or 0) + 1,
            "latency_ms": int(state.get("latency_ms") or 0) + latency_ms,
            "prompt_tokens": int(state.get("prompt_tokens") or 0) + prompt_tokens,
            "completion_tokens": int(state.get("completion_tokens") or 0) + completion_tokens,
            "total_tokens": int(state.get("total_tokens") or 0) + total_tokens,
        }
        if tool_calls:
            assistant_msg = {
                "role": "assistant",
                "content": content,
                "tool_calls": tool_calls,
            }
            update["messages"] = list(state.get("messages") or []) + [assistant_msg]
            update["pending_tool_calls"] = tool_calls
            update["raw_reply"] = ""
        else:
            update["pending_tool_calls"] = []
            update["raw_reply"] = content
        return update

    complete_fn = settings.get("complete_fn") or default_complete
    raw_reply = complete_fn(state["messages"])
    meta = get_last_call_meta()
    return {
        "raw_reply": raw_reply,
        "pending_tool_calls": [],
        "llm_calls": int(state.get("llm_calls") or 0) + 1,
        "latency_ms": int(state.get("latency_ms") or 0) + int(meta.get("latency_ms") or 0),
        "prompt_tokens": int(state.get("prompt_tokens") or 0) + int(meta.get("prompt_tokens") or 0),
        "completion_tokens": int(state.get("completion_tokens") or 0) + int(meta.get("completion_tokens") or 0),
        "total_tokens": int(state.get("total_tokens") or 0) + int(meta.get("total_tokens") or 0),
    }


def route_after_model(state: SqlState):
    if state.get("pending_tool_calls"):
        return "run_tools"
    return "interpret_status"


def run_tools(state: SqlState, config):
    bundle = _configurable(config)["bundle"]
    calls = list(state.get("pending_tool_calls") or [])
    messages = list(state.get("messages") or [])
    routed_tables = list(state.get("routed_tables") or [])
    seen_tables = set(routed_tables)
    tool_trace = list(state.get("tool_trace") or [])
    next_round = int(state.get("tool_rounds") or 0) + 1

    for idx, call in enumerate(calls):
        call_id = str((call or {}).get("id") or f"call_{next_round}_{idx}")
        fn = (call or {}).get("function") or {}
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments") or "{}"
        result_text, meta = execute_tool(name, raw_args, bundle)
        messages.append(
            {
                "role": "tool",
                "tool_call_id": call_id,
                "content": result_text,
            }
        )
        for table_name in meta.get("inspected_tables") or []:
            if table_name not in seen_tables:
                seen_tables.add(table_name)
                routed_tables.append(table_name)
        tool_trace.append(
            {
                "round": next_round,
                "name": name,
                "arguments": _truncate_args(raw_args),
                "result_chars": len(result_text),
            }
        )

    return {
        "messages": messages,
        "routed_tables": routed_tables,
        "tool_trace": tool_trace,
        "tool_rounds": next_round,
        "tool_calls_count": int(state.get("tool_calls_count") or 0) + len(calls),
        "pending_tool_calls": [],
    }


def interpret_status(state: SqlState, config):
    del config
    parsed = parse_model_status(state.get("raw_reply") or "")
    assistant = {"role": "assistant", "content": state.get("raw_reply") or ""}
    messages = list(state.get("messages") or []) + [assistant]
    update = {"parsed": parsed, "status": parsed["status"], "messages": messages}
    if (state.get("mode") or "cli") == "bot":
        turns = list(state.get("turns") or [])
        if int(state.get("repair_rounds") or 0) > 0 and turns and turns[-1].get("role") == "assistant":
            turns[-1] = assistant
        else:
            turns.append(assistant)
        update["turns"] = turns
    return update


def route_status(state: SqlState):
    return state.get("status") or "unsupported"


def scan_redlines(state: SqlState, config):
    bundle = _configurable(config)["bundle"]
    outcome = finalize_ok_outcome(state["parsed"], bundle, state.get("question") or "")
    repair_rounds = int(state.get("repair_rounds") or 0)
    if repair_rounds == 0:
        initial_alerts = list(outcome.get("redline_alerts") or [])
    else:
        initial_alerts = list(state.get("initial_redline_alerts") or [])

    outcome["engine"] = state.get("engine") or "workflow"
    outcome["repair_rounds"] = repair_rounds
    outcome["initial_redline_alerts"] = initial_alerts
    outcome["trace_id"] = state.get("trace_id") or ""
    outcome["routed_tables"] = list(state.get("routed_tables") or [])
    outcome["total_tables"] = int(state.get("total_tables") or 0)
    outcome["tool_rounds"] = int(state.get("tool_rounds") or 0)
    outcome["tool_calls_count"] = int(state.get("tool_calls_count") or 0)
    outcome["tool_trace"] = list(state.get("tool_trace") or [])
    return {
        "outcome": outcome,
        "initial_redline_alerts": initial_alerts,
        "terminal": "ok",
        "last_sql": outcome["sql"],
        "pending_clarify": False,
    }


def route_after_scan(state: SqlState):
    alerts = (state.get("outcome") or {}).get("redline_alerts") or []
    repair_rounds = int(state.get("repair_rounds") or 0)
    max_repairs = int(state.get("max_repair_rounds") or 0)
    if alerts and repair_rounds < max_repairs:
        return "repair_sql"
    return "reply"


def repair_sql(state: SqlState, config):
    del config
    alerts = (state.get("outcome") or {}).get("redline_alerts") or []
    next_round = int(state.get("repair_rounds") or 0) + 1
    bullet_lines = "\n".join(f"- {item}" for item in alerts)
    repair_prompt = (
        "你刚才生成的 SQL 未通过本地静态红线扫描，触发了以下违规项：\n"
        f"{bullet_lines}\n\n"
        "请只修复上述红线问题，保持原提问的指标口径、维度与时间轴不变，"
        "并继续严格按 JSON 协议（status=\"ok\"）输出完整结果。"
    )
    messages = list(state.get("messages") or []) + [{"role": "user", "content": repair_prompt}]
    return {
        "repair_rounds": next_round,
        "messages": messages,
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
    del config
    parsed = state.get("parsed") or {}
    outcome = {
        "status": "unsupported",
        "reason": parsed.get("reason") or "",
        "missing_tables": list(parsed.get("missing_tables") or []),
        "missing_columns": list(parsed.get("missing_columns") or []),
        "how_to_fix": parsed.get("how_to_fix") or "",
        "engine": state.get("engine") or "workflow",
        "llm_calls": int(state.get("llm_calls") or 0),
        "latency_ms": int(state.get("latency_ms") or 0),
        "total_tokens": int(state.get("total_tokens") or 0),
        "tool_rounds": int(state.get("tool_rounds") or 0),
        "tool_calls_count": int(state.get("tool_calls_count") or 0),
        "tool_trace": list(state.get("tool_trace") or []),
    }
    outcome["text"] = format_unsupported(outcome)
    return {
        "outcome": outcome,
        "terminal": "unsupported",
        "pending_clarify": False,
    }


def reply(state: SqlState, config):
    """Write the user-facing text and record optional telemetry."""
    from .bot.render import render_clarify, render_ok

    settings = _configurable(config)
    terminal = state.get("terminal") or ""
    outcome = state.get("outcome") or {}
    mode = state.get("mode") or "cli"
    reply_text = state.get("reply_text") or ""

    if terminal == "ok" and mode == "bot":
        reply_text = render_ok(outcome)
    elif terminal == "unsupported":
        reply_text = outcome.get("text") or format_unsupported(outcome)
    elif terminal == "ask":
        reply_text = render_clarify(outcome.get("clarify_question") or "", outcome.get("clarify_options") or [])
    elif terminal == "limit":
        reply_text = state.get("error_message") or CLARIFY_LIMIT_MESSAGE

    trace_store = settings.get("trace_store")
    if trace_store is not None:
        initial_alerts = state.get("initial_redline_alerts") or outcome.get("initial_redline_alerts") or []
        final_alerts = outcome.get("redline_alerts") or []
        metrics_used = [item.get("id") for item in (outcome.get("metrics") or []) if item.get("id")]
        trace_store.record(
            {
                "trace_id": state.get("trace_id") or outcome.get("trace_id") or "",
                "engine": state.get("engine") or "workflow",
                "mode": mode,
                "question": state.get("question") or state.get("incoming_text") or "",
                "terminal": terminal,
                "status": state.get("status") or "",
                "query_type": outcome.get("query_type") or "",
                "routed_tables": state.get("routed_tables") or [],
                "total_tables": state.get("total_tables") or 0,
                "tables_used": outcome.get("tables_used") or [],
                "metrics_used": metrics_used,
                "initial_redline_count": len(initial_alerts),
                "final_redline_count": len(final_alerts),
                "repair_rounds": int(state.get("repair_rounds") or 0),
                "clarify_rounds": int(state.get("clarify_rounds") or 0),
                "tool_rounds": int(state.get("tool_rounds") or 0),
                "tool_calls_count": int(state.get("tool_calls_count") or 0),
                "llm_calls": int(state.get("llm_calls") or 0),
                "latency_ms": int(state.get("latency_ms") or 0),
                "prompt_tokens": int(state.get("prompt_tokens") or 0),
                "completion_tokens": int(state.get("completion_tokens") or 0),
                "total_tokens": int(state.get("total_tokens") or 0),
                "sql": outcome.get("sql") or "",
            }
        )

    return {"reply_text": reply_text}


def build_sql_graph():
    graph = StateGraph(SqlState)
    graph.add_node("prepare_turn", prepare_turn)
    graph.add_node("call_model", call_model)
    graph.add_node("run_tools", run_tools)
    graph.add_node("interpret_status", interpret_status)
    graph.add_node("scan_redlines", scan_redlines)
    graph.add_node("repair_sql", repair_sql)
    graph.add_node("decide_clarify", decide_clarify)
    graph.add_node("explain_unsupported", explain_unsupported)
    graph.add_node("reply", reply)

    graph.add_edge(START, "prepare_turn")
    graph.add_edge("prepare_turn", "call_model")
    graph.add_conditional_edges(
        "call_model",
        route_after_model,
        {
            "run_tools": "run_tools",
            "interpret_status": "interpret_status",
        },
    )
    graph.add_edge("run_tools", "call_model")
    graph.add_conditional_edges(
        "interpret_status",
        route_status,
        {
            "ok": "scan_redlines",
            "clarify": "decide_clarify",
            "unsupported": "explain_unsupported",
        },
    )
    graph.add_conditional_edges(
        "scan_redlines",
        route_after_scan,
        {"repair_sql": "repair_sql", "reply": "reply"},
    )
    graph.add_edge("repair_sql", "call_model")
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


def invoke_sql_graph(
    state,
    *,
    bundle,
    today,
    engine="workflow",
    complete_fn=None,
    agent_complete_fn=None,
    clarify_fn=None,
    max_repair_rounds=None,
    max_tool_rounds=6,
    force_route=False,
    max_tables=6,
    route_threshold=8,
    trace_store=None,
):
    """Run the graph until it replies, refuses, or is waiting for the user."""
    repairs = _default_max_repair_rounds() if max_repair_rounds is None else max(0, int(max_repair_rounds))
    norm_engine = (engine or "workflow").strip().lower()
    if norm_engine not in ("workflow", "agent"):
        norm_engine = "workflow"
    initial = {
        "engine": norm_engine,
        "mode": "cli",
        "incoming_text": "",
        "incoming_kind": "text",
        "question": "",
        "messages": [],
        "turns": [],
        "pending_clarify": False,
        "clarify_rounds": 0,
        "repair_rounds": 0,
        "max_repair_rounds": repairs,
        "pending_tool_calls": [],
        "tool_rounds": 0,
        "max_tool_rounds": max(1, int(max_tool_rounds)),
        "tool_calls_count": 0,
        "tool_trace": [],
        "initial_redline_alerts": [],
        "routed_tables": [],
        "total_tables": len((bundle or {}).get("tables") or {}),
        "trace_id": "",
        "llm_calls": 0,
        "latency_ms": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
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
            "recursion_limit": 50,
            "configurable": {
                "bundle": bundle,
                "today": today,
                "engine": norm_engine,
                "complete_fn": complete_fn or default_complete,
                "agent_complete_fn": agent_complete_fn or default_complete_turn,
                "clarify_fn": clarify_fn,
                "force_route": force_route,
                "max_tables": max_tables,
                "route_threshold": route_threshold,
                "trace_store": trace_store,
            },
        },
    )
