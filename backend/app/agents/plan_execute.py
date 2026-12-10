"""子 Agent：先计划，执行阶段用与主 Agent 相同的查数工具做 ReAct，并可修订未执行步骤。"""
from __future__ import annotations
import contextvars
import re

from .. import llm
from ..config import (
    MAX_STEPS, PLAN_SOFT, PLAN_STEPS, RESULT_ROWS, SQL_IDLE_NUDGE, SQL_IDLE_STOP,
    STRATEGY_MAX_STEPS, STRATEGY_PLAN_SOFT, STRATEGY_PLAN_STEPS,
)
from ..schemas import Evidence, SubResult
from ..tools import sql_tool
from ..tools.batch import classify, formula_of, label, plan_hit, run_readonly, schema_hit
from ..tools.schemas import assistant_message, calls_to_pending, tool_message, worker_tools
from .textutil import _extract_block, _extract_json, _rows_preview

_bounds: contextvars.ContextVar[tuple[int, int, int]] = contextvars.ContextVar(
    "plan_bounds", default=(PLAN_SOFT, PLAN_STEPS, MAX_STEPS),
)
_kind: contextvars.ContextVar[str] = contextvars.ContextVar("expert_kind", default="analysis")
_upstream_ok: contextvars.ContextVar[bool] = contextvars.ContextVar("upstream_ok", default=False)


def _soft() -> int:
    return _bounds.get()[0]


def _hard() -> int:
    return _bounds.get()[1]


def _limit() -> int:
    return _bounds.get()[2]


def _heading() -> str:
    if _kind.get() == "strategy":
        return "该专家的运营建议"
    return "该专家的主要结论"


def worker_sys(ontology_enabled: bool) -> str:
    head = (
        "你是一位被派遣的分析专家子 Agent，严格按给定 Skill 的操作指引取数分析。\n"
        "分析目标是全体专家共用的问题，只说明指标、时间和要解释的变化，不是你的任务清单。计划只写你的技能方法里、并且这道题需要的取数。技能里没有的角度不要写进计划，也不要写进结论。\n"
        "先制定计划，再在执行中调用工具、观察结果，并可以修订尚未执行的步骤。\n"
        "用接口提供的函数调用工具，不要在正文里写工具名、参数或 JSON。\n"
        "一次回复最多调用 4 个函数。超过 4 个时，多出来的这一轮不会执行，要在下一次回复里继续。\n"
        "写 SQL、以及按结果修订计划，不要和给它们提供输入的工具放在同一次回复里。\n"
        "修订计划时单独输出 ```plan，只写尚未执行的步骤。可以新增、改写或删除这些步骤，也可以写 {\"steps\":[]} 放弃剩余步骤。计划控制在 "
        + str(PLAN_SOFT)
        + " 步以内，最多 "
        + str(PLAN_STEPS)
        + " 步，已完成的步骤不要再写进去。超过 "
        + str(PLAN_STEPS)
        + " 步的整份计划不会收下。做完 "
        + str(PLAN_SOFT)
        + " 步就建议收拢；已经写在计划里的可以做完，也可以再追加，总数到 "
        + str(PLAN_STEPS)
        + " 步为止。第 "
        + str(PLAN_STEPS)
        + " 步完成后只写 ```conclusion，有结果支撑的判断写上，没有结果的点不写。当前计划的步骤都已有查询结果、总数还没到 "
        + str(PLAN_STEPS)
        + " 时，不要直接查询，先用 ```plan 追加步骤，下一回复再查。同一次回复里，查询不能多于还没执行的步骤。数已经够回答问题时，也可以不必做完每一步，直接写 ```conclusion。\n"
        "计划步骤只写要查的数据，不要把 resolve_certified_metric、read_sql_plan、describe_schema、read_entity 写成步骤。这些工具不占用计划勾选。\n"
        "计划只写这个问题要回答的取数。技能里的其余下钻不是必做清单，和本题无关的不要写进计划。指标用问题点名的那个，技能里出现的指标名只是例子。\n"
        "问题要求的数已经取到后就写 ```conclusion，不必做完技能里的每一条。先用数据给出支撑判断，末尾以「## 该专家的主要结论」作为小标题。结论写判断和依据。给用户看的企业活跃分组用中文：新增、活跃、沉默、短期流失、长期流失，不要写 new、active、inactive、temporarilyLost、chronicallyLost。多项数字对照时，可以用 Markdown 表格，也可以写成句子，由你判断哪种更好读，不必每次都画表。不要写「分析已完成」「没有剩余步骤」这类执行状态。\n"
        "未成功执行过任何 SQL 之前，禁止输出 ```conclusion。不要调用 list_analyze_subagent、dispatch、report、finish。\n"
    )
    if ontology_enabled:
        body = (
            "本体访问开启。可以调用 read_entity、read_value_domain、read_relations、read_policies、"
            "read_logical_dataset、resolve_certified_metric、read_sql_plan、describe_schema、run_sql。\n"
            "口径和关联以工具返回为准。写 SQL 之前，更早的回复里必须已经成功调用 resolve_certified_metric 和 read_sql_plan。\n"
            "这两次成功之后就够了。后面的计划步骤直接 run_sql，不要为每一步重新读本体。修订计划不能代替取数。\n"
        )
    else:
        body = (
            "本体访问已关闭。不能调用实体、值域、关系、策略、逻辑数据集、认证指标和 SQL 规划。\n"
            "没有本体和认证指标，先调用 describe_schema 看物理表结构，再写 SQL。describe_schema 成功一次即可，后面的计划步骤直接 run_sql。修订计划不能代替取数。\n"
        )
    return head + body


WORKER_SYS = worker_sys(True)


def strategy_sys(ontology_enabled: bool) -> str:
    head = (
        "你是一位被派遣的运营专家子 Agent。你的任务是把已经完成的分析转成可以执行的动作，不是重新诊断。\n"
        "先制定计划，再在执行中调用工具、观察结果。计划只核实写建议还缺的一个切分。\n"
        "上游材料里已经有的总量不要再聚合。没有上游数字或本波查询支撑的动作不写。\n"
        "不写广告投放、库存补货、人员编制，也不要写你这个技能范围之外的手段。\n"
        "用接口提供的函数调用工具，不要在正文里写工具名、参数或 JSON。\n"
        "一次回复最多调用 4 个函数。超过 4 个时，多出来的这一轮不会执行，要在下一次回复里继续。\n"
        "写 SQL、以及按结果修订计划，不要和给它们提供输入的工具放在同一次回复里。\n"
        "修订计划时单独输出 ```plan，只写尚未执行的步骤。计划控制在 "
        + str(STRATEGY_PLAN_SOFT)
        + " 步以内，最多 "
        + str(STRATEGY_PLAN_STEPS)
        + " 步。超过 "
        + str(STRATEGY_PLAN_STEPS)
        + " 步的整份计划不会收下。回复上限 "
        + str(STRATEGY_MAX_STEPS)
        + " 次。数已经够写建议时直接写 ```conclusion，末尾用「## 该专家的运营建议」。\n"
        "建议写两到三则，每一则是一小段：先写动作方向，再写这个方向上可以落地的做法，并写上依据的数字。"
        "动作要落到本技能能用的杠杆上，写出对谁、做什么。不写「加强运营」「提升活跃」这类没有对象和做法的话。"
        "给用户看的企业活跃分组用中文：新增、活跃、沉默、短期流失、长期流失，不要写 new、active、inactive、temporarilyLost、chronicallyLost。\n"
        "计划步骤只写要核实的那个切分，不要把 resolve_certified_metric、read_sql_plan、describe_schema、read_entity 写成步骤。\n"
        "不要调用 list_analyze_subagent、dispatch、report、finish。\n"
    )
    if ontology_enabled:
        body = (
            "本体访问开启。可以调用 read_entity、read_value_domain、read_relations、read_policies、"
            "read_logical_dataset、resolve_certified_metric、read_sql_plan、describe_schema、run_sql。\n"
            "只有还缺一个切分时才查数。写 SQL 之前，更早的回复里必须已经成功调用 resolve_certified_metric 和 read_sql_plan。\n"
            "这两次成功之后就够了。后面直接 run_sql，不要为每一步重新读本体。\n"
        )
    else:
        body = (
            "本体访问已关闭。不能调用实体、值域、关系、策略、逻辑数据集、认证指标和 SQL 规划。\n"
            "只有还缺一个切分时才查数。先调用 describe_schema 看物理表结构，再写 SQL。describe_schema 成功一次即可。\n"
        )
    return head + body


_STRATEGY_SCOPE = (
    "你拿到的是已经完成的分析，不是一道重新诊断的题。"
    "计划只核实写建议还缺的一个切分。上游材料里已经有的总量不要再聚合。"
    "技能里没有的角度不要写进计划，也不要写进建议。"
)

_STRATEGY_PLAN_ASK = (
    "先制定计划，不要写 SQL，不要调用工具，不要写结论。\n"
    "只输出：\n"
    "```plan\n"
    '{"steps":[{"n":1,"action":"一句完整中文，写清要核实的那一个切分"}]}\n'
    "```\n"
    f"计划控制在 {STRATEGY_PLAN_SOFT} 步以内，最多 {STRATEGY_PLAN_STEPS} 步。"
    "超过这个上限的整份计划不会收下。已知总量不要再聚合。"
    "上游材料已经够写建议时，计划可以只有一步，下一步直接写 ```conclusion。"
    "结论末尾用「## 该专家的运营建议」。写两到三则，每一则先写动作方向，再写具体做法，并写上依据的数字。没有上游数字或查询支撑的动作不写。"
)


_PLAN_ASK = """先制定计划，不要写 SQL，不要调用工具，不要写结论。
只输出：
```plan
{"steps":[{"n":1,"action":"一句完整中文，写清查什么、口径、时间或范围"}]}
```
计划控制在 """ + str(PLAN_SOFT) + """ 步以内，最多 """ + str(PLAN_STEPS) + """ 步。超过 """ + str(PLAN_STEPS) + """ 步的整份计划不会收下。每步只写一条即将执行的取数：指标、维度、时间或范围。不要把 resolve_certified_metric、read_sql_plan、describe_schema、read_entity 写成计划步骤。计划只保留这个问题要回答的取数，技能里和本题无关的下钻不要写进去。指标用问题点名的那个，技能里出现的指标名只是例子。已知事实里已经有的总量不要再聚合。执行中可以再交 ```plan，新增、改写或删除尚未执行的步骤，总数仍不超过 """ + str(PLAN_STEPS) + """ 步。做完 """ + str(PLAN_SOFT) + """ 步后建议收拢；已经写在计划里的可以做完，也可以再追加到 """ + str(PLAN_STEPS) + """ 步。第 """ + str(PLAN_STEPS) + """ 步完成后只写结论。要放弃还没执行的步骤，单独输出一个 steps 为空数组的 ```plan。"""

_TRUNCATED = "达到 step 上限，结论不完整（已中止，不伪造完成）。"
_STALLED = "连续多轮没有新的查询结果，已停止该专家，不伪造结论。"
_GOAL_SCOPE = (
    "这段分析目标是全体专家共用的问题，只说明指标、时间和要解释的变化，不是你的任务清单。"
    "计划只写你的技能方法里、并且这道题需要的取数。技能里没有的角度不要写进计划，也不要写进结论。"
)


def _plan_steps(content: str) -> list[dict] | None:
    """解析 ```plan。返回 None 表示没有合法计划；空列表表示放弃剩余步骤。"""
    matched = re.search(r"```plan\s*([\s\S]*?)```", content or "", re.I)
    data = _extract_json(matched.group(1) if matched else (content or ""))
    if not isinstance(data, dict) or not isinstance(data.get("steps"), list):
        return None
    raw = data["steps"]
    steps: list[dict] = []
    for item in raw:
        if isinstance(item, str):
            action = item.strip()
        elif isinstance(item, dict):
            action = str(item.get("action") or item.get("text") or "").strip()
        else:
            action = ""
        if len(action) < 4:
            continue
        steps.append({"n": len(steps) + 1, "action": action})
    return steps


def _parse_plan(content: str) -> list[dict]:
    return _plan_steps(content) or []


def _renumber(steps: list[dict]) -> list[dict]:
    return [{"n": i + 1, "action": s["action"]} for i, s in enumerate(steps)]


def _norm_action(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").strip())


def _join_actions(steps: list[dict]) -> str:
    return "；".join(s["action"] for s in steps) or "（没有未执行步骤）"


def _soft_note() -> str:
    return (
        f"已完成 {_soft()} 步计划。建议收拢结论。"
        f"已经写在计划里的步骤可以做完，还可以追加步骤，总数最多 {_hard()} 步。"
        "数已经够回答时直接写 ```conclusion。"
        f"先写支撑判断，末尾用「## {_heading()}」给出判断。"
    )


def _extend_note() -> str:
    return (
        "当前计划中的取数都已完成。请根据这些真实结果写 ```conclusion。"
        f"先写支撑判断，末尾用「## {_heading()}」给出判断。"
        f"只有还缺一块数据时，才另起一轮用 ```plan 追加步骤，总数最多 {_hard()} 步。"
    )


def _lock_note() -> str:
    return (
        f"计划已到 {_hard()} 步上限。请基于当前查询结果写 ```conclusion。"
        "有结果支撑的判断写上，没有结果的点不写。不再接受新的计划和查询。"
        f"先写支撑判断，末尾用「## {_heading()}」给出判断。"
        "不要写查询，也不要写「分析已完成」这类执行状态。"
    )


def _overflow_note() -> str:
    return (
        "未执行：当前没有未执行的计划步骤。请直接写 ```conclusion。"
        f"只有还缺数据时，才另起一轮用 ```plan 追加步骤，总数最多 {_hard()} 步。"
    )
_TOOLISH = re.compile(r"DSML|invoke\s+name\s*=", re.I)


def _toolish(text: str) -> bool:
    body = (text or "").strip()
    if not body:
        return False
    if _TOOLISH.search(body):
        return True
    compact = re.sub(r"\s+", " ", body)
    return bool(re.match(r"(SELECT|WITH)\b", compact, re.I))


def _take_conclusion(content: str, allow_prose: bool) -> str:
    """只收下判断。工具标记和一条裸查询不是结论。计划做完后，同一轮里的结论优先于计划和查询。"""
    fenced = _extract_block(content, "conclusion")
    if fenced and not _toolish(fenced):
        return fenced.strip()
    if not allow_prose:
        return ""
    body = re.sub(r"```plan[\s\S]*?```", " ", content or "", flags=re.I)
    body = re.sub(r"```sql[\s\S]*?```", " ", body, flags=re.I).strip()
    if len(body) >= 40 and not _toolish(body):
        return body
    return ""


def _ready_conclusion(content: str, evidences: list, plan: list, index: int) -> str:
    if not evidences and not _upstream_ok.get():
        return ""
    plan_done = bool(plan) and (index >= len(plan) or index >= _hard())
    return _take_conclusion(content, plan_done or bool(_upstream_ok.get()))


def _tail_done_note(index: int) -> str:
    if index >= _hard():
        return _lock_note()
    if index >= _soft():
        return _soft_note() + "\n" + _extend_note()
    return _extend_note()


def _batch_note(plan: list[dict], index: int, before: int, evidences: list, follow: str) -> str:
    parts = [follow] if follow else []
    if evidences and index >= _hard():
        parts.append(_lock_note())
    else:
        if before < _soft() <= index:
            parts.append(_soft_note())
        if evidences and plan and index >= len(plan):
            parts.append(_extend_note())
    return "\n".join(parts)


def _exec_note(plan, index, before, ontology_enabled, metric_ready, plan_ready, schema_ready, evidences) -> str:
    """口径已经齐、这一轮又没有新 SQL 时，告诉模型下一回复直接查当前步骤。"""
    if evidences and (index >= len(plan) or index >= _hard()):
        return ""
    ready = (metric_ready and plan_ready) if ontology_enabled else schema_ready
    if ready and index == before and index < len(plan):
        return "口径和规划已经成功。下一回复只调用 run_sql，执行这一步：" + plan[index]["action"] + "。不要再读本体，不要改计划。"
    return ""


def _hold_queries(plan: list[dict], index: int, evidences: list) -> bool:
    """没有未执行步骤，或已经做满 10 步。这一回复不提供查询。"""
    if not plan or not evidences:
        return False
    return index >= _hard() or index >= len(plan)


def _stop_if_idle(stall, index, messages, plan_changed: bool = False) -> bool:
    mark = stall(index, plan_changed)
    if mark == "stop":
        return True
    if mark:
        messages.append({"role": "user", "content": mark})
    return False


def _revise_plan(plan: list[dict], index: int, fresh: list[dict], cap: int) -> tuple[list[dict], str]:
    """用新步骤替换尚未执行的尾巴。可以新增、改写或删除，总数不超过 cap。已完成步骤不重新排队。"""
    done = plan[:index]
    pending = plan[index:]
    if not fresh:
        new_plan = _renumber(done)
        if not new_plan[index:]:
            return new_plan, _tail_done_note(index)
        return new_plan, "计划已修订。尚未执行的步骤：" + _join_actions(new_plan[index:])

    seen = {_norm_action(s["action"]) for s in done}
    novel: list[dict] = []
    for step in fresh:
        key = _norm_action(step["action"])
        if not key or key in seen:
            continue
        seen.add(key)
        novel.append(step)
    pending_keys = [_norm_action(s["action"]) for s in pending]
    novel_keys = [_norm_action(s["action"]) for s in novel]
    if not novel or novel_keys == pending_keys:
        if not pending:
            return plan, _tail_done_note(index)
        if not novel:
            return plan, "这些步骤已经完成，计划不改。尚未执行的步骤：" + _join_actions(pending)
        return plan, "计划没有变化。请继续执行尚未完成的步骤：" + _join_actions(pending)
    room = max(cap - len(done), 0)
    if len(novel) > room:
        if pending:
            return plan, f"计划最多 {cap} 步，不能再新增。尚未执行的步骤仍是：" + _join_actions(pending)
        return plan, f"计划最多 {cap} 步，不能再新增。\n" + _tail_done_note(index)
    new_plan = _renumber(done + novel)
    new_pending = new_plan[len(done):]
    if not new_pending:
        return new_plan, _tail_done_note(len(done))
    return new_plan, "计划已修订。尚未执行的步骤：" + _join_actions(new_pending)


async def run_plan_execute(
    *,
    skill_id: str,
    skill_name: str,
    goal: str,
    question: str,
    model: str,
    emit,
    cursor,
    known_facts: str,
    card: dict,
    ontology_enabled: bool = True,
    expert_kind: str = "analysis",
    upstream: str = "",
) -> tuple[SubResult, dict]:
    kind = "strategy" if expert_kind == "strategy" else "analysis"
    bounds = (
        (STRATEGY_PLAN_SOFT, STRATEGY_PLAN_STEPS, STRATEGY_MAX_STEPS)
        if kind == "strategy"
        else (PLAN_SOFT, PLAN_STEPS, MAX_STEPS)
    )
    token_b = _bounds.set(bounds)
    token_k = _kind.set(kind)
    token_u = _upstream_ok.set(kind == "strategy" and bool((upstream or "").strip()))
    try:
        return await _run_plan_execute_inner(
            skill_id=skill_id,
            skill_name=skill_name,
            goal=goal,
            question=question,
            model=model,
            emit=emit,
            cursor=cursor,
            known_facts=known_facts,
            card=card,
            ontology_enabled=ontology_enabled,
            expert_kind=kind,
            upstream=upstream,
        )
    finally:
        _bounds.reset(token_b)
        _kind.reset(token_k)
        _upstream_ok.reset(token_u)


async def _run_plan_execute_inner(
    *,
    skill_id: str,
    skill_name: str,
    goal: str,
    question: str,
    model: str,
    emit,
    cursor,
    known_facts: str,
    card: dict,
    ontology_enabled: bool = True,
    expert_kind: str = "analysis",
    upstream: str = "",
) -> tuple[SubResult, dict]:
    from ..tools import skill_tools
    skill_card = skill_tools.render_skill_card(card)
    known_block = (
        f"【主 Agent 已查明的总量事实，可直接引用，禁止重复聚合同一总量】\n{known_facts}\n"
        if known_facts else ""
    )
    strategy = expert_kind == "strategy"
    scope = _STRATEGY_SCOPE if strategy else _GOAL_SCOPE
    plan_ask = _STRATEGY_PLAN_ASK if strategy else _PLAN_ASK
    system = strategy_sys(ontology_enabled) if strategy else worker_sys(ontology_enabled)
    task = (
        "【任务要求】先给出要核实的计划。上游已经够写建议时，下一步用 ```conclusion 写出运营建议；只在还缺一个切分时查数。"
        if strategy else
        "【任务要求】先给出本视角的取数计划，再按计划调用工具并执行；只基于真实 SQL 结果下结论。"
    )
    upstream_block = (upstream or "").strip()
    prompt_text = (
        f"【原始问题】{question}\n【分析目标】{goal}\n{scope}\n"
        f"【你的专家方法（Skill）】\n{skill_card}\n"
        + (f"\n{known_block}" if known_block else "")
        + (f"\n{upstream_block}\n" if upstream_block else "")
        + task
    )
    await emit({"type": "agent_prompt", "skill_id": skill_id, "prompt": prompt_text})
    opening = "\n".join([
        f"原始问题：{question}",
        f"分析目标：{goal}",
        scope,
        skill_card,
        known_block.strip(),
        upstream_block,
        plan_ask,
    ]).strip()
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": opening},
    ]
    usage = {"prompt": 0, "completion": 0, "total": 0}
    plan: list[dict] = []
    phase = "plan"
    index = 0
    evidences: list[Evidence] = []
    conclusion = ""
    metric_ready = False
    plan_ready = False
    schema_ready = False
    formula = ""
    idle = 0
    progress_at = 0

    def stall(at: int, extended: bool = False) -> str | None:
        nonlocal idle, progress_at
        # 新的成功查询才算进展。只改尚未执行的步骤不清零。
        # 计划做完后又追加了步骤，下一回复可以查，这一轮不算空转。
        # 计划做完后既不追加也不写结论，计入空转。
        if at > progress_at:
            progress_at = at
            idle = 0
            return None
        if extended:
            idle = 0
            return None
        idle += 1
        if idle >= SQL_IDLE_STOP:
            return "stop"
        if idle != SQL_IDLE_NUDGE or at >= len(plan) or at >= _hard():
            return None
        action = plan[at]["action"]
        ready = (metric_ready and plan_ready) if ontology_enabled else schema_ready
        if ready:
            return "口径和规划已经有了。下一回复只调用 run_sql，执行这一步：" + action + "。不要再读本体。"
        return "下一回复先取得这一步的口径和规划，拿到之后立刻写 SQL。不要重复阅读已经返回过的内容。"

    def stalled():
        return SubResult(
            skill_id=skill_id, skill_name=skill_name, conclusion=_STALLED,
            evidences=evidences, status="truncated", expert_kind=expert_kind,
        ), usage

    for step in range(1, _limit() + 1):
        await emit({
            "type": "agent_progress", "skill_id": skill_id,
            "skill_name": skill_name, "step": step,
        })
        offered = None if phase == "plan" or _hold_queries(plan, index, evidences) else worker_tools(ontology_enabled)
        resp = await llm.chat_stream(messages, model=model, tools=offered)
        for k in usage:
            usage[k] += (resp.get("usage") or {}).get(k, 0)
        content = resp.get("content") or ""
        tool_calls = list(resp.get("tool_calls") or [])
        messages.append(assistant_message(content, resp.get("reasoning") or "", tool_calls))

        if phase == "plan":
            parsed = _plan_steps(content)
            if not parsed:
                messages.append({"role": "user", "content": "没有解析到 ```plan JSON。请只输出计划，不要写 SQL，不要调用工具。"})
                continue
            if len(parsed) > _hard():
                messages.append({
                    "role": "user",
                    "content": (
                        f"计划最多 {_hard()} 步，这一份有 {len(parsed)} 步，整份不收下。"
                        f"请收成这道题真正要回答的取数，控制在 {_soft()} 步以内，再提交一次 ```plan。"
                    ),
                })
                continue
            plan = parsed
            await emit({"type": "worker_plan", "skill_id": skill_id, "thought": "", "steps": plan})
            phase = "exec"
            index = 0
            messages.append({
                "role": "user",
                "content": "计划已记录。现在用函数执行。一次回复最多 4 个函数。写 SQL 前先调用函数取得这一步需要的口径和规划。口径和规划已经成功之后，下一回复就调用 run_sql，不要再重复阅读本体。一次查询对应一步计划，不要在同一次回复里多带查询。不要在正文里写工具参数。",
            })
            continue

        has_plan = "```plan" in content.lower()
        tools = calls_to_pending(tool_calls)
        taken = _ready_conclusion(content, evidences, plan, index)
        if taken:
            conclusion = taken
            break
        locked = bool(evidences) and index >= _hard()
        held = _hold_queries(plan, index, evidences)
        if locked:
            if tools:
                _append_tool_results(messages, [
                    (str(tool.get("call_id") or ""), "未执行：" + _lock_note()) for tool in tools
                ], "")
            elif has_plan:
                messages.append({"role": "user", "content": _lock_note()})
            else:
                messages.append({"role": "user", "content": _lock_note() + "正文里的查询或工具调用不是结论。"})
            if _stop_if_idle(stall, index, messages):
                return stalled()
            continue
        if held and has_plan:
            tools = []
        elif held and tools:
            _append_tool_results(messages, [
                (str(tool.get("call_id") or ""), _overflow_note()) for tool in tools
            ], "")
            if _stop_if_idle(stall, index, messages):
                return stalled()
            continue
        before = index
        if tools and has_plan:
            _metric, plan_ready, schema_ready, formula, index, pieces = await _run_tools(
                tools, skill_id, emit, cursor, goal, plan, index, evidences,
                ontology_enabled, metric_ready, plan_ready, schema_ready, formula,
            )
            metric_ready = _metric
            follow = (
                _exec_note(plan, index, before, ontology_enabled, metric_ready, plan_ready, schema_ready, evidences)
                or "同一次回复里既有工具又有新计划。这一轮只处理工具，计划不改。请在看见结果后再单独修订计划。"
            )
            _append_tool_results(messages, pieces, _batch_note(plan, index, before, evidences, follow))
            if _stop_if_idle(stall, index, messages):
                return stalled()
            continue
        if tools:
            metric_ready, plan_ready, schema_ready, formula, index, pieces = await _run_tools(
                tools, skill_id, emit, cursor, goal, plan, index, evidences,
                ontology_enabled, metric_ready, plan_ready, schema_ready, formula,
            )
            follow = _exec_note(
                plan, index, before, ontology_enabled, metric_ready, plan_ready, schema_ready, evidences,
            )
            _append_tool_results(messages, pieces, _batch_note(plan, index, before, evidences, follow))
            if _stop_if_idle(stall, index, messages):
                return stalled()
            continue
        if has_plan:
            fresh = _plan_steps(content)
            previous = plan
            if fresh is None:
                messages.append({"role": "user", "content": "没有解析到新的 ```plan。未执行步骤保持不变。"})
                extended = False
            else:
                plan, note = _revise_plan(plan, index, fresh, _hard())
                await emit({"type": "worker_plan", "skill_id": skill_id, "thought": "", "steps": plan})
                messages.append({"role": "user", "content": note})
                extended = index >= len(previous) and index < len(plan)
            if _stop_if_idle(stall, index, messages, extended):
                return stalled()
            continue
        ready = (metric_ready and plan_ready) if ontology_enabled else schema_ready
        action = plan[index]["action"] if index < len(plan) else ""
        if evidences and index >= len(plan):
            nudge = _tail_done_note(index)
        elif ready and action:
            nudge = "口径和规划已经成功。下一回复只调用 run_sql，执行这一步：" + action + "。不要再读本体。"
        else:
            nudge = (
                "这一步需要调用函数，或在看见结果后单独用 ```plan 新增、改写或删除未执行步骤，或在已有 SQL 结果后输出 ```conclusion。"
                f"一次最多 4 个函数。计划控制在 {_soft()} 步以内，最多 {_hard()} 步。一次查询对应一步计划。不要在正文里写工具参数。"
            )
        messages.append({"role": "user", "content": nudge})
        if _stop_if_idle(stall, index, messages):
            return stalled()

    else:
        conclusion = conclusion or _TRUNCATED
        return SubResult(
            skill_id=skill_id, skill_name=skill_name, conclusion=conclusion,
            evidences=evidences, status="truncated", expert_kind=expert_kind,
        ), usage

    return SubResult(
        skill_id=skill_id, skill_name=skill_name, conclusion=conclusion,
        evidences=evidences, status="done", expert_kind=expert_kind,
    ), usage


def _append_tool_results(messages: list[dict], pieces: list[tuple[str, str]], note: str) -> None:
    if not pieces:
        if note:
            messages.append({"role": "user", "content": note})
        return
    if note:
        call_id, text = pieces[-1]
        pieces[-1] = (call_id, text + "\n" + note)
    for cid, body in pieces:
        messages.append(tool_message(cid, body))


async def _run_tools(tools, skill_id, emit, cursor, goal, plan, index, evidences,
                     ontology_enabled, metric_ready, plan_ready, schema_ready, formula):
    decisions = classify(
        tools, ontology_enabled=ontology_enabled, metric_ready=metric_ready,
        plan_ready=plan_ready, schema_ready=schema_ready, skills_listed=False,
        has_sql=bool(evidences), dispatched=False, allow_orchestrator=False,
    )
    pieces: list[tuple[str, str]] = []
    any_skipped = False
    for item in decisions:
        tool = item["tool"]
        name = str(tool.get("tool") or "")
        call_id = str(tool.get("call_id") or "")
        if not item["run"]:
            any_skipped = True
            pieces.append((call_id, "未执行：" + item["reason"]))
            await emit({
                "type": "tool_call", "skill_id": skill_id, "tool": name or "unknown",
                "title": "未执行", "detail": item["reason"], "body": label(tool),
            })
            continue
        if name == "run_sql":
            if index >= len(plan) or index >= _hard():
                body = "未执行：" + _lock_note() if index >= _hard() else _overflow_note()
                pieces.append((call_id, body))
                await emit({
                    "type": "tool_call", "skill_id": skill_id, "tool": "run_sql",
                    "title": "未执行", "detail": "没有未执行的计划步骤", "body": label(tool),
                })
                continue
            sql = str(tool.get("sql") or "")
            res = sql_tool.run_sql(sql, cursor=cursor)
            action = plan[index]["action"] if index < len(plan) else "run_sql"
            if res.get("error"):
                body = res["error"]
                detail = body
                title = "run_sql"
            else:
                shown = res["rows"][:RESULT_ROWS]
                body = f"SQL 结果（{res['row_count']} 行）：\n{_rows_preview(shown, res['row_count'])}"
                detail = f"返回 {res['row_count']} 行"
                title = action
                ev = Evidence(metric=goal, formula=formula, sql=res["sql"], row_count=res["row_count"], rows=shown)
                evidences.append(ev)
                await emit({
                    "type": "step_log", "skill_id": skill_id, "step": index + 1,
                    "kind": "sql", "text": res["sql"], "action": action, "thought": "",
                })
                index += 1
            pieces.append((call_id, body))
            await emit({
                "type": "tool_call", "skill_id": skill_id, "tool": "run_sql",
                "title": title, "detail": detail, "sql": res.get("sql") or sql,
            })
            continue
        body = run_readonly(tool)
        pieces.append((call_id, body))
        await emit({
            "type": "tool_call", "skill_id": skill_id, "tool": name,
            "title": name, "detail": label(tool)[:180], "body": body,
        })
        if name == "resolve_certified_metric":
            got = formula_of(body)
            if got:
                metric_ready = True
                formula = got
        elif name == "read_sql_plan" and plan_hit(body):
            plan_ready = True
        elif name == "describe_schema" and schema_hit(body):
            schema_ready = True
    if pieces and any_skipped:
        call_id, text = pieces[-1]
        pieces[-1] = (call_id, text + "\n请在下一次回复里继续调用未执行的这些工具。")
    return metric_ready, plan_ready, schema_ready, formula, index, pieces
