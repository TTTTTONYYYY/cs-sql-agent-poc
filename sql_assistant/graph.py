"""Three-node LangGraph for a single user turn."""
import json
import uuid
from datetime import date

from langgraph.graph import END, START, StateGraph
from typing_extensions import TypedDict

from .conversation import CLARIFY_LIMIT_MESSAGE
from .generator import finalize_ok_outcome, format_unsupported, parse_model_status
from .llm import clear_last_call_meta, complete_turn, get_last_call_meta
from .loader import build_agent_system_prompt, load_bundle
from .redline_checker import check_sql_redlines
from .tools import AGENT_TOOLS, execute_tool

COUNTERS = ("llm_calls", "latency_ms", "prompt_tokens", "completion_tokens", "total_tokens",
            "tool_rounds", "tool_calls_count")


class SqlState(TypedDict, total=False):
    messages: list
    pending_tool_calls: list
    max_tool_rounds: int
    tool_rounds: int
    tool_calls_count: int
    tool_trace: list
    inspected_tables: list
    llm_calls: int
    latency_ms: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    outcome: dict


def call_model(state: SqlState, config):
    model = config["configurable"]["complete_fn"]
    allow_tools = state["tool_rounds"] < state["max_tool_rounds"]
    messages = list(state["messages"])
    if not allow_tools:
        messages[0] = {"role": "system", "content": messages[0]["content"] + "\n工具轮数已达上限。请基于已有信息返回最终 JSON。"}
    clear_last_call_meta()
    response = model(messages, tools=AGENT_TOOLS if allow_tools else None,
                     tool_choice="auto" if allow_tools else None)
    if isinstance(response, str):
        response = {"content": response}
    meta = get_last_call_meta()
    update = {"llm_calls": state["llm_calls"] + 1}
    for key in ("latency_ms", "prompt_tokens", "completion_tokens", "total_tokens"):
        update[key] = state[key] + int(response.get(key) or meta.get(key) or 0)
    calls = response.get("tool_calls") or []
    content = response.get("content") or ""
    if calls:
        if not allow_tools:
            raise ValueError("工具轮数已达上限，模型未返回最终结果。")
        if not isinstance(calls, list) or any(not isinstance(c, dict) or not isinstance(c.get("function"), dict) for c in calls):
            raise ValueError("模型工具请求格式异常。")
        ids = [c.get("id") for c in calls]
        if any(not isinstance(i, str) or not i for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("工具请求缺少唯一调用 ID。")
        update["messages"] = messages + [{"role": "assistant", "content": content, "tool_calls": calls}]
        update["pending_tool_calls"] = calls
    else:
        update["outcome"] = parse_model_status(content)
    return update


def route_after_model(state: SqlState):
    if state.get("pending_tool_calls"):
        return "run_tools"
    return "scan_redlines" if state["outcome"]["status"] == "ok" else END


def _truncate_args(raw_args):
    text = str(raw_args or "").strip()
    return text if len(text) <= 200 else text[:197] + "..."


def run_tools(state: SqlState, config):
    bundle = config["configurable"]["bundle"]
    calls = list(state.get("pending_tool_calls") or [])
    messages = list(state.get("messages") or [])
    inspected_tables = list(state.get("inspected_tables") or [])
    seen_tables = set(inspected_tables)
    tool_trace = list(state.get("tool_trace") or [])
    next_round = int(state.get("tool_rounds") or 0) + 1

    for call in calls:
        call_id = call["id"]
        fn = call["function"]
        name = str(fn.get("name") or "")
        raw_args = fn.get("arguments", "{}")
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
                inspected_tables.append(table_name)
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
        "inspected_tables": inspected_tables,
        "tool_trace": tool_trace,
        "tool_rounds": next_round,
        "tool_calls_count": int(state.get("tool_calls_count") or 0) + len(calls),
        "pending_tool_calls": [],
    }


def scan_redlines(state: SqlState, config):
    draft = state["outcome"]
    try:
        risk, reason = check_sql_redlines(draft["sql"])
    except Exception:
        risk, reason = "unknown", "本地风险检查失败"
    if risk != "pass":
        return {"outcome": {"status": "blocked", "risk": risk, "reason": reason}}
    return {"outcome": finalize_ok_outcome(draft, config["configurable"]["bundle"])}


def build_sql_graph():
    graph = StateGraph(SqlState)
    graph.add_node("call_model", call_model)
    graph.add_node("run_tools", run_tools)
    graph.add_node("scan_redlines", scan_redlines)
    graph.add_edge(START, "call_model")
    graph.add_conditional_edges("call_model", route_after_model, ["run_tools", "scan_redlines", END])
    graph.add_edge("run_tools", "call_model")
    graph.add_edge("scan_redlines", END)
    return graph.compile()


_GRAPH = build_sql_graph()


def get_sql_graph():
    return _GRAPH


def invoke_sql_graph(state, *, bundle=None, today=None, complete_fn=None, max_tool_rounds=6, trace_store=None):
    """A clarification ends this invocation. Only conversational messages survive across turns."""
    from .bot.render import render_clarify, render_ok

    bundle = bundle or load_bundle()
    incoming = state["incoming_text"].strip()
    pending = state.get("pending_clarify", False)
    rounds = state.get("clarify_rounds", 0) if pending else 0
    question = state.get("last_question") if pending else incoming
    today = date.fromisoformat(state["as_of"]) if pending and state.get("as_of") else today or date.today()
    turns = list(state.get("turns") or [])
    if not pending:
        turns = turns[-2:]
    turns.append({"role": "user", "content": incoming})
    budget = max(1, int(max_tool_rounds))
    prompt = build_agent_system_prompt(today=today, bundle=bundle, max_tool_rounds=budget)
    initial = {
        **dict.fromkeys(COUNTERS, 0),
        "messages": [{"role": "system", "content": prompt}, *turns],
        "max_tool_rounds": budget, "tool_trace": [], "inspected_tables": [],
    }
    result = get_sql_graph().invoke(initial, config={
        "configurable": {"bundle": bundle, "complete_fn": complete_fn or complete_turn},
        "recursion_limit": 2 * budget + 4,
    })
    outcome = result["outcome"]
    terminal = outcome["status"]
    if terminal == "clarify" and rounds >= 2:
        outcome = {"status": "limit", "reason": CLARIFY_LIMIT_MESSAGE}
        terminal = "limit"
    if terminal == "clarify":
        rounds += 1
        terminal = "ask"
        text = render_clarify(outcome["clarify_question"], outcome["clarify_options"])
    elif terminal == "ok":
        text = render_ok(outcome)
    elif terminal == "unsupported":
        text = format_unsupported(outcome)
    elif terminal == "blocked":
        text = f"已暂停交付 SQL。{outcome['reason']}，请人工复核需求。"
    else:
        text = CLARIFY_LIMIT_MESSAGE

    if terminal in ("ask", "ok"):
        turns.append({"role": "assistant", "content": json.dumps(outcome, ensure_ascii=False)})
    else:
        turns = []
    stats = {key: result[key] for key in (*COUNTERS, "tool_trace", "inspected_tables")}
    trace_id = uuid.uuid4().hex[:12]
    outcome.update(stats, trace_id=trace_id, clarification_rounds=rounds)
    if trace_store is not None:
        trace_store.record({
            **outcome, "mode": state.get("mode", "cli"), "terminal": terminal,
            "question": question, "clarify_rounds": rounds, "metrics_used": [
                m["id"] for m in outcome.get("metrics", [])
            ],
        })
    return {
        **stats, "terminal": terminal, "outcome": outcome, "reply_text": text,
        "trace_id": trace_id, "turns": turns, "last_question": question,
        "last_sql": outcome.get("sql", ""), "clarify_rounds": rounds,
        "pending_clarify": terminal == "ask", "as_of": today.isoformat(),
    }
