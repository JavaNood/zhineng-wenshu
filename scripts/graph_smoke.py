"""LangGraph 编排结构测试：不调真实 LLM。

校验主图节点、专家并行汇聚、单专家异常隔离、step 上限，以及提示词仍要求模型自己判断要不要分析。
"""
from __future__ import annotations
import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "backend"))

from app import llm
from app.agents import executors, orchestrator
from app.agents.fusion import build_fuse_ask
from app.agents.main_react import MAIN_SYS
from app.agents.orchestrator import orchestrate
from app.agents.plan_execute import WORKER_SYS, strategy_sys
from app.config import MAX_PARALLEL, MAX_STEPS
from app.db import init_db
from app.store.session import create_session, drop_session
from app.tools import sql_tool


def _prompts_unchanged() -> None:
    assert WORKER_SYS.startswith("你是一位被派遣的分析专家") and "data_map" not in WORKER_SYS
    assert "resolve_certified_metric" in WORKER_SYS and "一次回复最多调用 4 个函数" in WORKER_SYS
    assert "```tools" not in WORKER_SYS and "```tools" not in MAIN_SYS
    assert "可以新增、改写或删除" in WORKER_SYS
    assert "控制在 6 步以内，最多 10 步" in WORKER_SYS
    assert "不是你的任务清单" in WORKER_SYS
    assert "不要把某一位专家的拆法写进 goal" in MAIN_SYS
    assert "不能让总步数超过第一次收下的计划" not in WORKER_SYS
    assert MAIN_SYS.startswith("你是智能问数的主 Agent")
    assert "一次回复最多调用 4 个函数" in MAIN_SYS
    assert "report 成功后由你判断" in MAIN_SYS
    assert "report 成功后本轮结束" not in MAIN_SYS
    assert "本会话已确认事实" in MAIN_SYS
    assert "不要为同一口径再 run_sql" in MAIN_SYS
    assert "list_strategy_subagent" in MAIN_SYS
    assert "suggestions" in MAIN_SYS
    strategy = strategy_sys(True)
    assert strategy.startswith("你是一位被派遣的运营专家")
    assert "控制在 3 步以内，最多 6 步" in strategy
    assert "该专家的运营建议" in strategy
    assert "广告投放" in strategy


def _graph_shape() -> None:
    names = set(orchestrator.GRAPH.get_graph().nodes)
    assert {"main", "tools", "nudge", "worker", "collect_workers", "finish"} <= names
    assert "ontology" not in names


def _call(fake_seq: list[int], name: str, arguments: dict) -> dict:
    fake_seq[0] += 1
    return {
        "id": f"call_{fake_seq[0]}",
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
    }


def _names(messages: list[dict]) -> list[str]:
    names = []
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            names.append((call.get("function") or {}).get("name") or "")
    return names


def _asked(messages: list[dict]) -> str:
    """当前问题。跳过已确认事实和融合专家名单。"""
    for message in messages:
        if message.get("role") != "user":
            continue
        text = message.get("content") or ""
        if text.startswith("本会话已确认事实") or text.startswith("本会话已有的融合专家"):
            continue
        return text
    return ""


def _last_user(messages: list[dict]) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return message.get("content") or ""
    return ""


class _Fake:
    def __init__(self):
        self.worker_users: list[str] = []
        self.main_users: list[str] = []
        self.calls = 0
        self._seq = [0]

    async def __call__(self, messages, model=None, on_reasoning=None, on_content=None, tools=None):
        self.calls += 1
        sys_msg = messages[0]["content"] if messages else ""
        last = messages[-1].get("content") or "" if messages else ""
        usage = {"prompt": 2, "completion": 1, "total": 3}
        if on_reasoning and sys_msg.startswith("你是智能问数的主 Agent"):
            await on_reasoning("本步思考。")
        if sys_msg.startswith("你是智能问数的主 Agent"):
            assert tools and any(item["function"]["name"] == "run_sql" for item in tools)
            question = _asked(messages)
            self.main_users.append(last)
            content, calls = self._main(question, messages)
            return {"content": content, "reasoning": "本步思考。", "tool_calls": calls, "usage": usage}
        if sys_msg.startswith("你是一位被派遣的运营专家"):
            user_blob = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "user")
            if "计划已记录" in user_blob or "计划已修订" in user_blob:
                assert tools, "运营专家执行阶段必须带上 tools"
            else:
                assert not tools
            self.worker_users.append(last)
            content, calls = self._strategy_worker(messages)
            return {"content": content, "reasoning": "", "tool_calls": calls, "usage": usage}
        if sys_msg.startswith("你是一位被派遣的分析专家"):
            user_blob = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "user")
            blob = "\n".join(
                m.get("content") or "" for m in messages if m.get("role") != "system"
            )
            if "取数都已完成" in blob:
                assert not tools
            elif "计划已记录" in user_blob or "计划已修订" in user_blob:
                assert tools, "执行阶段必须带上 tools"
            else:
                assert not tools
            self.worker_users.append(last)
            content, calls = self._worker(messages)
            return {"content": content, "reasoning": "", "tool_calls": calls, "usage": usage}
        return {"content": "", "reasoning": "", "tool_calls": [], "usage": usage}

    def _main(self, question: str, messages: list[dict]) -> tuple[str, list[dict]]:
        why = any(w in question for w in ("为什么", "原因", "下降", "组合"))
        names = _names(messages)
        last_user = _last_user(messages)
        if last_user.startswith("工具 dispatch"):
            return "专家结论已经齐了，开始汇总。", [_call(self._seq, "finish", {
                "summary": "两位专家都指向结构变化。",
                "consensus": [{"point": "结构变化", "support": ["active-status", "channel-source"]}],
                "divergences": [],
            })]
        if "你好" in question and not names:
            return "你好，需要问数直接说。", [_call(self._seq, "finish", {"summary": "你好，需要问数直接说。"})]
        if "有什么数据" in question and not names:
            return "范围整理如下。", [_call(self._seq, "finish", {
                "summary": "## 企业日\n一行一个企业。\n\n## 用户日\n一行一个用户的一天。",
            })]
        if "resolve_certified_metric" not in names:
            return "先对齐认证指标和 SQL 规划。", [
                _call(self._seq, "resolve_certified_metric", {"metric": "注册企业数"}),
                _call(self._seq, "read_sql_plan", {"metric": "注册企业数"}),
            ]
        if "run_sql" not in names:
            return "按认证口径查注册企业数。", [_call(self._seq, "run_sql", {
                "sql": "SELECT COUNT(DISTINCT enterprise_id) AS registered_enterprises FROM enterprise_day WHERE dt = '20260630'",
            })]
        if "report" not in names:
            return "把查到的数值告诉用户。", [_call(self._seq, "report", {"text": "注册企业数已取到。"})]
        if why and "list_analyze_subagent" not in names:
            return "数值已经有了，接下来看有哪些专家。", [_call(self._seq, "list_analyze_subagent", {})]
        if why and "dispatch" not in names:
            skills = (
                ["active-status", "industry-region"]
                if "组合" in question
                else ["active-status", "channel-source"]
            )
            return "选两个互补的专家来解释原因。", [_call(self._seq, "dispatch", {
                "skills": skills, "goal": "解释注册企业数下降",
            })]
        return "数值已经回答完。", [_call(self._seq, "finish", {"summary": "注册企业数已取到。"})]

    def _worker(self, messages: list[dict]) -> tuple[str, list[dict]]:
        last = messages[-1].get("content") or ""
        if messages[-1].get("role") == "user" and "先制定计划" in last:
            return (
                "```plan\n"
                '{"steps":[{"n":1,"action":"按渠道对比两期注册企业数并计算差额"},'
                '{"n":2,"action":"按门店列出注册企业数下降最多的前十家"}]}\n```'
            ), []
        if any("计划中的取数都已完成" in (m.get("content") or "") for m in messages):
            return "```conclusion\n注册企业数见上方查询。\n## 该专家的主要结论\n注册企业数已取到。\n```", []
        names = _names(messages)
        if "resolve_certified_metric" not in names:
            return "先取口径和规划。", [
                _call(self._seq, "resolve_certified_metric", {"metric": "注册企业数"}),
                _call(self._seq, "read_sql_plan", {"metric": "注册企业数"}),
            ]
        return "按计划查这一步。", [_call(self._seq, "run_sql", {
            "sql": "SELECT COUNT(DISTINCT enterprise_id) AS registered_enterprises FROM enterprise_day WHERE dt = '20260630'",
        })]

    def _strategy_worker(self, messages: list[dict]) -> tuple[str, list[dict]]:
        last = messages[-1].get("content") or ""
        if "先制定计划" in last:
            return (
                "```plan\n"
                '{"steps":[{"n":1,"action":"核对上游结论里已经给出的缺口，不重复聚合总量"}]}\n```'
            ), []
        return (
            "```conclusion\n按上游数字给出动作。\n## 该专家的运营建议\n把缺口最大的门店补到目标。\n```"
        ), []


async def _run(question: str, fake: _Fake) -> tuple[list[dict], object]:
    llm.chat_stream = fake
    seen = {}
    original = orchestrator.GRAPH.ainvoke

    async def wrapped(state, config=None, **kwargs):
        seen["config"] = config
        seen["context"] = kwargs.get("context")
        return await original(state, config=config, **kwargs)

    orchestrator.GRAPH.ainvoke = wrapped
    events: list[dict] = []

    async def emit(ev: dict):
        events.append(ev)

    try:
        session = create_session(question, "deepseek-chat")
        await orchestrate(question, "deepseek-chat", emit, session)
    finally:
        orchestrator.GRAPH.ainvoke = original
    assert seen["config"]["max_concurrency"] == MAX_PARALLEL == 3
    assert seen["config"]["recursion_limit"] == orchestrator.OUTER_RECURSION_LIMIT
    assert set(seen["context"]) == {"emit", "session"}
    assert not any(e["type"] == "error" for e in events)
    blob = json.dumps(events, ensure_ascii=False)
    for banned in (
        "数值部分我已经直接查到",
        "不固定派齐",
        "位专家已完成",
        "形成查询结论",
        "形成分析结论",
        "通读可用分析本领",
        "执行查询 · run_sql",
        "查阅本体 · 对齐指标口径",
    ):
        assert banned not in blob, banned
    return events, session


async def _chat(fake: _Fake) -> None:
    events, session = await _run("你好", fake)
    types = [e["type"] for e in events]
    assert "chat_answer" not in types
    assert types.count("tokens") == 1
    assert "query_answer" not in types
    assert "final" not in types
    assert "agent_start" not in types
    assert any(e["type"] == "act" and e.get("text") == "你好，需要问数直接说。" for e in events)
    assert not any(e["type"] == "tool_call" and e.get("tool") == "finish" for e in events)
    assert session.tokens["total"] > 0
    assert session.sub_results == []


async def _scope_answer(fake: _Fake) -> None:
    events, _session = await _run("有什么数据", fake)
    types = [e["type"] for e in events]
    assert any(e["type"] == "act" and e.get("text") == "范围整理如下。" for e in events)
    answers = [e for e in events if e["type"] == "query_answer"]
    assert len(answers) == 1
    assert "一行一个企业" in answers[0]["text"]
    assert "chat_answer" not in types
    assert "final" not in types


async def _merged_query(fake: _Fake) -> None:
    events, _session = await _run("请看两年注册企业数", fake)
    assert sum(1 for e in events if e["type"] == "query_answer") == 1
    onto_at = next(i for i, e in enumerate(events)
                   if e["type"] == "tool_call" and e.get("tool") == "resolve_certified_metric"
                   and e.get("skill_id") == "main")
    sql_at = next(i for i, e in enumerate(events)
                  if e["type"] == "tool_call" and e.get("tool") == "run_sql" and e.get("skill_id") == "main")
    assert events[onto_at]["skill_id"] == "main"
    assert "注册企业数" in (events[onto_at].get("body") or "")
    assert onto_at < sql_at
    assert any(e["type"] == "reasoning" and i < onto_at for i, e in enumerate(events))
    assert any(e["type"] == "act" and i < onto_at for i, e in enumerate(events))
    answer_at = next(i for i, e in enumerate(events) if e["type"] == "query_answer")
    answer = events[answer_at]
    assert "注册企业数" in answer["text"]
    assert answer["evidences"]
    assert not any(e["type"] == "agent_start" for e in events)
    assert not any(e["type"] == "tool_call" and e.get("tool") in ("list_analyze_subagent", "dispatch") for e in events)
    assert any(
        e["type"] == "act" and "数值已经回答完" in (e.get("text") or "") and i > answer_at
        for i, e in enumerate(events)
    )
    assert [e["type"] for e in events].count("query_answer") == 1
    assert events[-1]["type"] == "tokens"


async def _analysis(fake: _Fake) -> None:
    events, session = await _run("注册企业数为什么下降", fake)
    starts = [e["skill_id"] for e in events if e["type"] == "agent_start"]
    assert starts == ["active-status", "channel-source"] or set(starts) == {
        "active-status", "channel-source"}
    assert len(starts) == 2
    assert [r["skill_id"] for r in session.sub_results] == [
        "active-status", "channel-source"]
    assert all(r["status"] == "done" for r in session.sub_results)
    texts = "".join(e.get("text") or "" for e in events if e["type"] == "reasoning")
    assert "本步思考。" in texts
    skills_at = next(i for i, e in enumerate(events) if e["type"] == "tool_call" and e.get("tool") == "list_analyze_subagent")
    dispatch_at = next(i for i, e in enumerate(events) if e["type"] == "tool_call" and e.get("tool") == "dispatch")
    assert skills_at < dispatch_at
    done_at = max(i for i, e in enumerate(events) if e["type"] == "sub_done")
    final_at = next(i for i, e in enumerate(events) if e["type"] == "final")
    assert any(e["type"] == "act" and "汇总" in (e.get("text") or "") and done_at < i < final_at
               for i, e in enumerate(events))
    assert any(e["type"] == "reasoning" and done_at < i < final_at for i, e in enumerate(events))
    for sid in ("active-status", "channel-source"):
        plan = next(e for e in events if e["type"] == "worker_plan" and e["skill_id"] == sid)
        sqls = [e for e in events if e["type"] == "step_log" and e["skill_id"] == sid and e["kind"] == "sql"]
        assert [s["action"] for s in plan["steps"]] == [e["action"] for e in sqls]
        assert plan["steps"][0]["action"].startswith("按渠道对比")
    assert not any(e["type"] == "step_log" and e.get("kind") == "think" for e in events)
    obs = next(u for u in reversed(fake.main_users) if u.startswith("工具 dispatch"))
    assert obs.find("活跃状态") < obs.find("获客渠道")
    assert any(e["type"] == "consensus" for e in events)
    final = next(e for e in events if e["type"] == "final")
    assert final["summary"] == "两位专家都指向结构变化。"
    assert [e["type"] for e in events].count("tokens") == 1
    assert session.final and session.final["summary"] == final["summary"]


async def _query_then_analysis(fake: _Fake) -> None:
    events, session = await _run("组合问题：注册企业数以及为什么下降", fake)
    initials = [u for u in fake.worker_users if u.startswith("原始问题")]
    assert len(initials) == 2
    assert all("注册企业数已取到" in u and "禁止重复聚合同一总量" in u for u in initials)
    assert [r["skill_id"] for r in session.sub_results] == [
        "active-status", "industry-region"]
    q_at = next(i for i, e in enumerate(events) if e["type"] == "query_answer")
    a_at = next(i for i, e in enumerate(events) if e["type"] == "agent_start")
    onto_at = next(i for i, e in enumerate(events)
                   if e["type"] == "tool_call" and e.get("tool") == "resolve_certified_metric"
                   and e.get("skill_id") == "main")
    assert onto_at < q_at < a_at


async def _isolated_failure(fake: _Fake) -> None:
    real = executors.run_skill_worker

    async def wrapped(*args, **kwargs):
        if args and args[0] == "channel-source":
            raise RuntimeError("boom")
        return await real(*args, **kwargs)

    executors.run_skill_worker = wrapped
    try:
        events, session = await _run("注册企业数为什么下降需要诊断", fake)
    finally:
        executors.run_skill_worker = real
    assert [r["skill_id"] for r in session.sub_results] == [
        "active-status", "channel-source"]
    assert session.sub_results[0]["status"] == "done"
    assert session.sub_results[1]["status"] == "error"
    assert "boom" in session.sub_results[1]["conclusion"]
    assert any(e["type"] == "final" for e in events)


async def _step_cap() -> None:
    calls = {"n": 0}

    async def think(messages, model=None, on_reasoning=None, on_content=None, tools=None):
        calls["n"] += 1
        return {"content": "仍在思考下一步。", "reasoning": "", "tool_calls": [],
                "usage": {"prompt": 1, "completion": 1, "total": 2}}

    llm.chat_stream = think
    events: list[dict] = []

    async def emit(ev: dict):
        events.append(ev)

    init_db()
    sub, usage = await executors.run_skill_worker(
        "active-status", "解释下降", "为什么下降", "deepseek-chat",
        emit, sql_tool.new_cursor(),
    )
    assert calls["n"] == MAX_STEPS == 30
    assert sub.status == "truncated"
    assert sub.conclusion == "达到 step 上限，结论不完整（已中止，不伪造完成）。"
    assert sub.evidences == []
    assert sum(1 for e in events if e["type"] == "step_log") == 0
    assert usage["total"] == 60


def _plan_revision() -> None:
    from app.agents.plan_execute import _revise_plan

    plan = [
        {"n": 1, "action": "按客户等级对比两期注册企业数"},
        {"n": 2, "action": "按是否新客首单对比两期注册企业数"},
        {"n": 3, "action": "按是否企业客户对比两期注册企业数"},
        {"n": 4, "action": "按订单状态对比两期退款金额"},
    ]
    cap = 20
    grown = plan + [{"n": 5, "action": "按促销标记交叉客户等级"}]
    extended, note = _revise_plan(plan, 4, grown, cap)
    assert [s["action"] for s in extended] == [s["action"] for s in plan] + ["按促销标记交叉客户等级"]
    assert note.startswith("计划已修订")
    assert "按促销标记交叉客户等级" in note

    same, note = _revise_plan(plan, 2, plan, cap)
    assert [s["action"] for s in same] == [s["action"] for s in plan]
    assert "没有变化" in note

    rewritten = [
        {"n": 1, "action": "按客户等级对比两期注册企业数"},
        {"n": 2, "action": "按是否新客首单对比两期注册企业数"},
        {"n": 3, "action": "改写后的企业客户对照"},
        {"n": 4, "action": "改写后的退款对照"},
    ]
    revised, note = _revise_plan(plan, 2, rewritten, cap)
    assert [s["action"] for s in revised] == [
        "按客户等级对比两期注册企业数",
        "按是否新客首单对比两期注册企业数",
        "改写后的企业客户对照",
        "改写后的退款对照",
    ]
    assert note.startswith("计划已修订")

    longer = rewritten + [{"n": 5, "action": "再加一步促销交叉"}]
    added, note = _revise_plan(plan, 2, longer, cap)
    assert [s["action"] for s in added] == [
        "按客户等级对比两期注册企业数",
        "按是否新客首单对比两期注册企业数",
        "改写后的企业客户对照",
        "改写后的退款对照",
        "再加一步促销交叉",
    ]
    assert note.startswith("计划已修订")

    held, note = _revise_plan(plan, 2, longer, 4)
    assert held == plan
    assert "不能再新增" in note
    assert "按是否企业客户对比两期注册企业数" in note

    dropped, note = _revise_plan(plan, 2, [], cap)
    assert [s["action"] for s in dropped] == [s["action"] for s in plan[:2]]
    assert "取数都已完成" in note

    from app.agents.plan_execute import PLAN_STEPS, _plan_steps, _take_conclusion
    assert PLAN_STEPS == 10
    too_long = "```plan\n{\"steps\":[" + ",".join(
        '{"n":%d,"action":"按维度%d对比两期注册企业数"}' % (i, i) for i in range(1, 12)
    ) + "]}\n```"
    parsed = _plan_steps(too_long)
    assert parsed is not None and len(parsed) == 11
    held_all, note = _revise_plan(plan, 0, parsed, PLAN_STEPS)
    assert held_all == plan
    assert "不能再新增" in note
    dsml = '<｜｜DSML｜｜ invoke name="run_sql"> SELECT 1'
    assert _take_conclusion(dsml, True) == ""
    assert _take_conclusion("SELECT 1", True) == ""
    assert "团购" in _take_conclusion(
        "```conclusion\n增长来自企业团购。\n## 该专家的主要结论\n增长来自团购。\n```",
        False,
    )
    mixed = (
        "量价几乎各占一半，订单量与客单价同向小幅上升，没有单一因素主导。"
        "\n## 该专家的主要结论\n增长来自企业团购。\n"
        "```plan\n{\"steps\":[{\"n\":6,\"action\":\"再按渠道拆开两期注册企业数\"}]}\n```"
    )
    assert "企业团购" in _take_conclusion(mixed, True)
    assert _take_conclusion(mixed, False) == ""


def _turn_ledger() -> None:
    session = create_session("q0", "deepseek-chat")
    try:
        assert session.prior_facts() == []
        session.note_summary("你好")
        assert session.prior_facts()[0]["summary"] == "你好"
        session.note_report("报告0")
        for index in range(1, 6):
            session.begin_question(f"q{index}", "deepseek-chat", True)
            session.note_report(f"报告{index}")
        facts = session.prior_facts()
        assert [item["question"] for item in facts] == [f"q{index}" for index in range(2, 6)]
        assert session.latest_report() == "报告5"
        assert all(item["question"] != "q0" for item in session.turns)
        session.note_summary("你好")
        assert session.has_prior_analysis() is False
        session.cut_memory()
        assert session.prior_facts() == []
        assert session.latest_report() == ""
        session.begin_question("after-cut", "deepseek-chat", False)
        session.note_report("报告新")
        assert [item["question"] for item in session.prior_facts()] == ["after-cut"]
        assert session.latest_report() == "报告新"
    finally:
        drop_session(session.session_id)


class _Recall(_Fake):
    """第二问已有注册企业数报告，直接派专家，不再查总量。"""

    def __init__(self):
        super().__init__()
        self.first_main = None

    def _main(self, question: str, messages: list[dict]) -> tuple[str, list[dict]]:
        del question
        if self.first_main is None:
            self.first_main = [{"role": item.get("role"), "content": item.get("content")} for item in messages]
        names = _names(messages)
        last_user = _last_user(messages)
        if last_user.startswith("工具 dispatch"):
            return "专家结论已经齐了，开始汇总。", [_call(self._seq, "finish", {
                "summary": "变化来自结构。",
                "consensus": [{"point": "结构变化", "support": ["active-status", "channel-source"]}],
                "divergences": [],
            })]
        if "list_analyze_subagent" not in names:
            return "两年注册企业数已经有了，我来选专家解释变化。", [_call(self._seq, "list_analyze_subagent", {})]
        if "dispatch" not in names:
            return "派两位专家解释这个变化。", [_call(self._seq, "dispatch", {
                "skills": ["active-status", "channel-source"],
                "goal": "解释12年和13年注册企业数的变化。已报告：注册企业数已取到。",
            })]
        return "数值已经回答完。", [_call(self._seq, "finish", {"summary": "注册企业数已取到。"})]


async def _followup_memory() -> None:
    first = _Fake()
    llm.chat_stream = first
    events: list[dict] = []

    async def emit(ev: dict):
        events.append(ev)

    session = create_session("12年和13年的注册企业数多少", "deepseek-chat")
    try:
        await orchestrate(session.question, "deepseek-chat", emit, session)
        assert session.latest_report() == "注册企业数已取到。"
        session.begin_question("变化的原因是什么", "deepseek-chat", True)
        recall = _Recall()
        llm.chat_stream = recall
        follow: list[dict] = []

        async def emit_follow(ev: dict):
            follow.append(ev)

        await orchestrate("变化的原因是什么", "deepseek-chat", emit_follow, session)
        users = [item["content"] for item in (recall.first_main or []) if item["role"] == "user"]
        assert users[0].startswith("本会话已确认事实")
        assert "12年和13年的注册企业数多少" in users[0]
        assert "注册企业数已取到。" in users[0]
        assert users[-1] == "变化的原因是什么"
        main_tools = [ev["tool"] for ev in follow if ev["type"] == "tool_call" and ev.get("skill_id") == "main"]
        assert "run_sql" not in main_tools
        assert "report" not in main_tools
        assert main_tools.index("list_analyze_subagent") < main_tools.index("dispatch")
        initials = [text for text in recall.worker_users if text.startswith("原始问题")]
        assert len(initials) == 2
        assert all("注册企业数已取到。" in text and "禁止重复聚合同一总量" in text for text in initials)
        assert all("解释12年和13年注册企业数的变化" in text for text in initials)
        assert any(ev["type"] == "final" and ev["summary"] == "变化来自结构。" for ev in follow)
    finally:
        drop_session(session.session_id)


def _tool_text(messages: list[dict]) -> str:
    return "\n".join(m.get("content") or "" for m in messages if m.get("role") == "tool")


def _at(events: list[dict], pred) -> int:
    return next(i for i, event in enumerate(events) if pred(event))


class _StrategyLoop(_Fake):
    """同一句里既要变化、又要运营建议。"""

    def _main(self, question: str, messages: list[dict]) -> tuple[str, list[dict]]:
        names = _names(messages)
        last_user = _last_user(messages)
        if last_user.startswith("工具 dispatch") and "运营专家刚刚返回" in last_user:
            return "我咨询了获客运营专家-小冉、激活运营专家-小许，他们给出的建议汇总如下。", [
                _call(self._seq, "finish", {
                    "summary": "两位分析专家都指向结构变化。",
                    "consensus": [{"point": "结构变化", "support": ["active-status", "channel-source"]}],
                    "divergences": [],
                    "suggestions": [
                        {"expert": "获客运营专家-小冉", "action": "补齐缺口最大的门店", "because": "上游指出结构变化"},
                        {"expert": "激活运营专家-小许", "action": "稳住贡献下降的渠道", "because": "上游指出结构变化"},
                    ],
                })]
        if last_user.startswith("工具 dispatch") and "分析专家刚刚返回" in last_user:
            if "list_strategy_subagent" not in names:
                return "分析已经齐了。我先看一下有哪些运营专家。", [_call(self._seq, "list_strategy_subagent", {})]
            return "分析汇总：注册企业数变化来自结构。我派获客运营专家-小冉和激活运营专家-小许。", [
                _call(self._seq, "dispatch", {
                    "skills": ["acquire-ops", "activate-ops"],
                    "goal": "基于注册企业数变化来自结构，给出运营建议。",
                })]
        if "resolve_certified_metric" not in names:
            return "先对齐认证指标和 SQL 规划。", [
                _call(self._seq, "resolve_certified_metric", {"metric": "注册企业数"}),
                _call(self._seq, "read_sql_plan", {"metric": "注册企业数"}),
            ]
        if "run_sql" not in names:
            return "按认证口径查数。", [_call(self._seq, "run_sql", {
                "sql": "SELECT COUNT(DISTINCT enterprise_id) AS registered_enterprises FROM enterprise_day WHERE dt = '20260630'",
            })]
        if "report" not in names:
            return "把查到的数值告诉用户。", [_call(self._seq, "report", {"text": "注册企业数已取到。"})]
        if "list_analyze_subagent" not in names:
            text = "数值已经有了，接下来看有哪些分析专家。"
            if "订单量" in question:
                text = "对照上一年同期看订单量。接下来看有哪些分析专家。"
            return text, [_call(self._seq, "list_analyze_subagent", {})]
        if names.count("dispatch") < 1:
            return "选两个分析专家解释变化。", [_call(self._seq, "dispatch", {
                "skills": ["active-status", "channel-source"],
                "goal": "解释注册企业数变化",
            })]
        return "数值已经回答完。", [_call(self._seq, "finish", {"summary": "注册企业数已取到。"})]


def _strategy_order(events: list[dict]) -> None:
    report_at = _at(events, lambda e: e["type"] == "tool_call" and e.get("tool") == "report" and e.get("skill_id") == "main")
    analysis_at = _at(events, lambda e: e["type"] == "tool_call" and e.get("tool") == "dispatch" and "小王" in (e.get("detail") or ""))
    analysis_done = max(
        i for i, e in enumerate(events)
        if e["type"] == "sub_done" and e["sub"]["skill_id"] in ("active-status", "channel-source")
    )
    listed_at = _at(events, lambda e: e["type"] == "tool_call" and e.get("tool") == "list_strategy_subagent" and e.get("title") != "未执行")
    strategy_at = _at(events, lambda e: e["type"] == "tool_call" and e.get("tool") == "dispatch" and "小冉" in (e.get("detail") or ""))
    strategy_done = max(
        i for i, e in enumerate(events)
        if e["type"] == "sub_done" and e["sub"]["skill_id"] in ("acquire-ops", "activate-ops")
    )
    final_at = _at(events, lambda e: e["type"] == "final")
    assert report_at < analysis_at < analysis_done < listed_at < strategy_at < strategy_done < final_at
    final = events[final_at]
    assert final["summary"]
    assert len(final.get("suggestions") or []) >= 1


async def _strategy_same_turn() -> None:
    fake = _StrategyLoop()
    events, session = await _run(
        "2024年和2025年注册企业数多少，变化的原因是什么，有什么策略", fake)
    try:
        _strategy_order(events)
        opens = [text for text in fake.worker_users if "【上游材料】" in text]
        assert len(opens) == 2
        assert all("【分析汇总】" in text and "该专家的主要结论" in text for text in opens)
        ask = build_fuse_ask(session)
        assert ask is not None
        ids = [item["skill_id"] for item in ask["options"] if item.get("kind") == "expert"]
        assert ids == ["active-status", "channel-source"]
        assert all((item.get("expert_kind") or "analysis") == "strategy"
                   for item in session.sub_results if item["skill_id"] in ("acquire-ops", "activate-ops"))
    finally:
        drop_session(session.session_id)


async def _strategy_compare_window() -> None:
    fake = _StrategyLoop()
    events, session = await _run("2025年的订单量是多少，有什么运营建议", fake)
    try:
        _strategy_order(events)
        first_agent = _at(events, lambda e: e["type"] == "agent_start")
        assert any(
            e["type"] == "act" and "对照上一年同期" in (e.get("text") or "") and i < first_agent
            for i, e in enumerate(events)
        )
    finally:
        drop_session(session.session_id)


class _NeedAnalysisFirst(_Fake):
    def _main(self, question: str, messages: list[dict]) -> tuple[str, list[dict]]:
        del question
        names = _names(messages)
        last_user = _last_user(messages)
        blob = _tool_text(messages)
        if last_user.startswith("工具 dispatch"):
            return "分析专家已经齐了，开始汇总。", [_call(self._seq, "finish", {
                "summary": "变化来自结构。",
                "consensus": [{"point": "结构变化", "support": ["active-status", "channel-source"]}],
                "divergences": [],
            })]
        if "还没有分析汇总" in blob and "list_analyze_subagent" not in names:
            return "还没有分析，我先看分析专家。", [_call(self._seq, "list_analyze_subagent", {})]
        if "list_strategy_subagent" not in names:
            return "用户要建议，我先看运营专家。", [_call(self._seq, "list_strategy_subagent", {})]
        if "dispatch" not in names:
            return "派两位分析专家解释变化。", [_call(self._seq, "dispatch", {
                "skills": ["active-status", "channel-source"],
                "goal": "解释已报告注册企业数的变化。",
            })]
        return "数值已经回答完。", [_call(self._seq, "finish", {"summary": "注册企业数已取到。"})]


async def _strategy_needs_analysis() -> None:
    llm.chat_stream = _NeedAnalysisFirst()
    events: list[dict] = []

    async def emit(ev: dict):
        events.append(ev)

    session = create_session("12年和13年的注册企业数多少", "deepseek-chat")
    try:
        session.note_report("注册企业数已取到。")
        assert session.has_prior_analysis() is False
        session.begin_question("有什么运营建议", "deepseek-chat", True)
        await orchestrate("有什么运营建议", "deepseek-chat", emit, session)
        rejected = _at(events, lambda e: e["type"] == "tool_call" and e.get("tool") == "list_strategy_subagent" and e.get("title") == "未执行")
        listed = _at(events, lambda e: e["type"] == "tool_call" and e.get("tool") == "list_analyze_subagent")
        started = _at(events, lambda e: e["type"] == "agent_start")
        assert "还没有分析汇总" in (events[rejected].get("detail") or "")
        assert rejected < listed < started
    finally:
        drop_session(session.session_id)


class _AdviceFollowup(_Fake):
    def _main(self, question: str, messages: list[dict]) -> tuple[str, list[dict]]:
        del question
        names = _names(messages)
        last_user = _last_user(messages)
        if last_user.startswith("工具 dispatch") and "运营专家刚刚返回" in last_user:
            return "我咨询了获客运营专家-小冉，建议汇总如下。", [_call(self._seq, "finish", {
                "summary": "变化来自结构。",
                "consensus": [],
                "divergences": [],
                "suggestions": [
                    {"expert": "获客运营专家-小冉", "action": "补齐缺口最大的门店", "because": "上游指出结构变化"},
                ],
            })]
        if "list_strategy_subagent" not in names:
            return "上一问的分析已经有了，我来看运营专家。", [_call(self._seq, "list_strategy_subagent", {})]
        if "dispatch" not in names:
            return "我派获客运营专家-小冉。", [_call(self._seq, "dispatch", {
                "skills": ["acquire-ops"],
                "goal": "基于已有分析给出门店动作。",
            })]
        return "建议已经汇总。", [_call(self._seq, "finish", {"summary": "变化来自结构。"})]


async def _strategy_from_prior_analysis() -> None:
    fake = _AdviceFollowup()
    llm.chat_stream = fake
    events: list[dict] = []

    async def emit(ev: dict):
        events.append(ev)

    session = create_session("注册企业数为什么变化", "deepseek-chat")
    try:
        session.note_report("注册企业数已取到。")
        session.note_analysis("变化来自结构。")
        session.note_analyses([{"name": "活跃状态诊断专家-小王", "conclusion": "结构变化。\n## 该专家的主要结论\n结构变化。"}])
        session.begin_question("有什么运营建议", "deepseek-chat", True)
        await orchestrate("有什么运营建议", "deepseek-chat", emit, session)
        main_tools = [ev["tool"] for ev in events if ev["type"] == "tool_call" and ev.get("skill_id") == "main" and ev.get("title") != "未执行"]
        assert "run_sql" not in main_tools
        assert "list_analyze_subagent" not in main_tools
        assert main_tools.index("list_strategy_subagent") < main_tools.index("dispatch")
        starts = [ev["skill_id"] for ev in events if ev["type"] == "agent_start"]
        assert starts == ["acquire-ops"]
        opens = [text for text in fake.worker_users if "【上游材料】" in text]
        assert len(opens) == 1
        assert "结构变化" in opens[0]
        assert "该专家的主要结论" in opens[0]
    finally:
        drop_session(session.session_id)


class _MixedDispatch(_Fake):
    def _main(self, question: str, messages: list[dict]) -> tuple[str, list[dict]]:
        del question
        names = _names(messages)
        blob = _tool_text(messages)
        if "不能混入" in blob or "只能派刚列出的运营专家" in blob:
            return "这次不派了。", [_call(self._seq, "finish", {"summary": "这次不派了。"})]
        if "list_strategy_subagent" not in names:
            return "看运营专家。", [_call(self._seq, "list_strategy_subagent", {})]
        return "把分析和运营一起派。", [_call(self._seq, "dispatch", {
            "skills": ["acquire-ops", "active-status"],
            "goal": "混合派工。",
        })]


async def _strategy_mixed_rejected() -> None:
    llm.chat_stream = _MixedDispatch()
    events: list[dict] = []

    async def emit(ev: dict):
        events.append(ev)

    session = create_session("注册企业数为什么变化", "deepseek-chat")
    try:
        session.note_analysis("变化来自结构。")
        session.begin_question("有什么运营建议", "deepseek-chat", True)
        await orchestrate("有什么运营建议", "deepseek-chat", emit, session)
        assert not any(ev["type"] == "agent_start" for ev in events)
        rejected = next(ev for ev in events if ev["type"] == "tool_call" and ev.get("tool") == "dispatch")
        assert rejected.get("title") == "未执行"
        assert "不能混入" in (rejected.get("detail") or "") or "运营专家" in (rejected.get("detail") or "")
    finally:
        drop_session(session.session_id)


def _fusion_skips_strategy() -> None:
    class Both:
        sub_results = [
            {"skill_id": "active-status", "skill_name": "活跃状态诊断专家-小王", "expert_kind": "analysis"},
            {"skill_id": "channel-source", "skill_name": "获客渠道诊断专家-小张", "expert_kind": "analysis"},
            {"skill_id": "acquire-ops", "skill_name": "获客运营专家-小冉", "expert_kind": "strategy"},
        ]

    ask = build_fuse_ask(Both())
    assert ask is not None
    ids = [item["skill_id"] for item in ask["options"] if item.get("kind") == "expert"]
    assert ids == ["active-status", "channel-source"]

    class Only:
        sub_results = [
            {"skill_id": "acquire-ops", "skill_name": "获客运营专家-小冉", "expert_kind": "strategy"},
        ]

    assert build_fuse_ask(Only()) is None


async def main() -> None:
    _prompts_unchanged()
    _graph_shape()
    _plan_revision()
    _turn_ledger()
    _fusion_skips_strategy()
    init_db()
    original = llm.chat_stream
    try:
        await _chat(_Fake())
        await _scope_answer(_Fake())
        await _merged_query(_Fake())
        await _analysis(_Fake())
        await _query_then_analysis(_Fake())
        await _isolated_failure(_Fake())
        await _step_cap()
        await _followup_memory()
        await _strategy_same_turn()
        await _strategy_compare_window()
        await _strategy_needs_analysis()
        await _strategy_from_prior_analysis()
        await _strategy_mixed_rejected()
    finally:
        llm.chat_stream = original
    print("GRAPH SMOKE PASS")


if __name__ == "__main__":
    asyncio.run(main())
