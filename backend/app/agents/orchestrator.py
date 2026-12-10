"""LangGraph 主图：主 Agent 一轮一个工具，分析专家用 Send 并行，并行度 ≤ 3。

不挂 checkpoint。单次对话的状态只活在这一次 ainvoke 里。
"""
from __future__ import annotations
import operator
from typing import Annotated, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.runtime import Runtime
from langgraph.types import Send

from ..config import MAX_PARALLEL
from ..skills import loader as skilllib
from ..tools import sql_tool
from . import executors
from .main_react import (
    dispatch_observation,
    initial_messages,
    main_turn,
    nudge_node,
    tools_node,
)
from .runtime import GraphContext


class OrchestratorState(TypedDict):
    question: str
    model: str
    messages: list
    step: int
    route: str
    pending: dict
    nudge: str
    ontology_enabled: bool
    metric_ready: bool
    plan_ready: bool
    schema_ready: bool
    metric_formula: str
    skills_listed: bool
    has_sql: bool
    reported: bool
    dispatched: bool
    selected_skills: list
    analysis_goal: str
    known_facts: Annotated[list[str], operator.add]
    evidences: Annotated[list[dict], operator.add]
    worker_packets: Annotated[list[dict], operator.add]
    packet_cursor: int
    listed_kind: str
    analysis_dispatched: bool
    strategy_dispatched: bool
    analysis_returned: bool
    strategy_returned: bool
    analysis_summary: str
    dispatch_wave: str
    upstream: str


def _initial(question: str, model: str, ontology_enabled: bool = True, session=None) -> OrchestratorState:
    session_id = getattr(session, "session_id", None)
    prior = session.prior_facts() if session is not None else []
    latest = session.latest_report() if session is not None else ""
    return {
        "question": question,
        "model": model,
        "messages": initial_messages(question, ontology_enabled, session_id, prior),
        "step": 0,
        "route": "",
        "pending": [],
        "nudge": "",
        "ontology_enabled": ontology_enabled,
        "metric_ready": False,
        "plan_ready": False,
        "schema_ready": False,
        "metric_formula": "",
        "skills_listed": False,
        "has_sql": False,
        "reported": False,
        "dispatched": False,
        "selected_skills": [],
        "analysis_goal": "",
        "known_facts": [latest] if latest else [],
        "evidences": [],
        "worker_packets": [],
        "packet_cursor": 0,
        "listed_kind": "",
        "analysis_dispatched": False,
        "strategy_dispatched": False,
        "analysis_returned": bool(session.has_prior_analysis()) if session is not None else False,
        "strategy_returned": False,
        "analysis_summary": "",
        "dispatch_wave": "",
        "upstream": "",
    }


def fan_out(state: OrchestratorState):
    skills = state.get("selected_skills") or []
    if not skills:
        return "collect_workers"
    known = "\n".join(state.get("known_facts") or [])
    goal = state.get("analysis_goal") or state["question"]
    return [
        Send("worker", {
            "skill_id": sid,
            "goal": goal,
            "question": state["question"],
            "model": state["model"],
            "known_facts_text": known,
            "ontology_enabled": bool(state.get("ontology_enabled", True)),
            "upstream": state.get("upstream") or "",
            "ord": i,
        })
        for i, sid in enumerate(skills)
    ]


def after_main(state: OrchestratorState):
    route = state.get("route") or "finish"
    if route == "stop":
        return "finish"
    if route in ("tools", "nudge"):
        return route
    return "finish"


def after_tools(state: OrchestratorState):
    if state.get("route") == "dispatch":
        return fan_out(state)
    if state.get("route") == "stop":
        return "finish"
    return "main"


async def worker_node(state: dict, runtime: Runtime) -> dict:
    emit = runtime.context["emit"]
    session = runtime.context["session"]
    session_id = getattr(session, "session_id", None)
    sid = state["skill_id"]
    try:
        card = skilllib.get_skill(sid, session_id) or {}
        sname = card.get("title") or sid
        kind = card.get("expert_kind") or "analysis"
        await emit({
            "type": "agent_start", "skill_id": sid, "skill_name": sname, "expert_kind": kind,
        })
        cursor = sql_tool.new_cursor()
        sub, usage = await executors.run_skill_worker(
            sid, state["goal"], state["question"], state["model"], emit, cursor,
            known_facts=state.get("known_facts_text") or "",
            ontology_enabled=bool(state.get("ontology_enabled", True)),
            session_id=session_id,
            upstream=state.get("upstream") or "",
        )
        data = sub.to_dict()
        data["expert_kind"] = data.get("expert_kind") or kind
        packet = {"sub": data, "usage": usage, "ord": state.get("ord", 0)}
        await emit({"type": "sub_done", "sub": packet["sub"]})
        return {"worker_packets": [packet]}
    except Exception as res:
        kind = (skilllib.get_skill(sid, session_id) or {}).get("expert_kind") or "analysis"
        sub = {
            "skill_id": sid,
            "skill_name": sid,
            "conclusion": f"专家 {sid} 执行异常：{type(res).__name__}: {res}",
            "status": "error",
            "note": "已隔离，不影响其他专家",
            "evidences": [],
            "expert_kind": kind,
        }
        await emit({"type": "sub_done", "sub": sub})
        return {"worker_packets": [{"sub": sub, "usage": {}, "ord": state.get("ord", 0)}]}


async def collect_workers(state: OrchestratorState, runtime: Runtime) -> dict:
    session = runtime.context["session"]
    start = state.get("packet_cursor") or 0
    batch = sorted(state["worker_packets"][start:], key=lambda p: p.get("ord", 0))
    subs = []
    for pkt in batch:
        session.add_tokens(pkt.get("usage") or {})
        session.add_sub_result(pkt["sub"])
        subs.append(pkt["sub"])
    wave = state.get("dispatch_wave") or "analysis"
    messages = list(state["messages"]) + [{
        "role": "user",
        "content": dispatch_observation(subs, wave),
    }]
    if wave == "analysis":
        session.note_analyses([
            {
                "name": item.get("skill_name") or item.get("skill_id") or "",
                "conclusion": item.get("conclusion") or "",
            }
            for item in subs
        ])
    done = {"strategy_returned": True} if wave == "strategy" else {"analysis_returned": True}
    return {
        "packet_cursor": len(state["worker_packets"]),
        "messages": messages,
        "dispatch_wave": "",
        **done,
    }


async def finish_node(state: OrchestratorState, runtime: Runtime) -> dict:
    del state
    await runtime.context["emit"]({
        "type": "tokens",
        "tokens": runtime.context["session"].turn_tokens,
    })
    return {}


def _build():
    g = StateGraph(OrchestratorState, context_schema=GraphContext)
    g.add_node("main", main_turn)
    g.add_node("tools", tools_node)
    g.add_node("nudge", nudge_node)
    g.add_node("worker", worker_node)
    g.add_node("collect_workers", collect_workers)
    g.add_node("finish", finish_node)
    g.add_edge(START, "main")
    g.add_conditional_edges("main", after_main, ["tools", "nudge", "finish"])
    g.add_conditional_edges("tools", after_tools, ["main", "worker", "collect_workers", "finish"])
    g.add_edge("nudge", "main")
    g.add_edge("worker", "collect_workers")
    g.add_edge("collect_workers", "main")
    g.add_edge("finish", END)
    return g.compile(name="qa-orchestrator")


GRAPH = _build()

# 主循环每轮最多两个超步，再加上最多 3 个专家；真正的 30 步在专家计划执行里。
OUTER_RECURSION_LIMIT = 200


async def orchestrate(question: str, model: str, emit, session) -> None:
    enabled = bool(getattr(session, "ontology_enabled", True))
    await GRAPH.ainvoke(
        _initial(question, model, enabled, session),
        context={"emit": emit, "session": session},
        config={
            "max_concurrency": MAX_PARALLEL,
            "recursion_limit": OUTER_RECURSION_LIMIT,
        },
    )
