"""主 Agent 的 ReAct：一次回复可以调用多个互不依赖的工具，结果合成一次状态更新。"""
from __future__ import annotations

from langgraph.runtime import Runtime

from .. import llm
from ..config import MAX_SUB_AGENTS, RESULT_ROWS, STRATEGY_MAX_SUB_AGENTS
from ..schemas import Evidence, FinalResult
from ..skills import loader as skilllib
from ..tools import sql_tool
from ..tools.batch import classify, formula_of, label, plan_hit, run_readonly, schema_hit
from ..tools.schemas import assistant_message, calls_to_pending, main_tools, tool_message
from .textutil import _rows_preview

MAIN_MAX_TURNS = 32

_BATCH_RULES = f"""
用接口提供的函数调用工具。不要在正文里写工具名、参数、tool_use 或 JSON。
一次回复最多调用 4 个函数。只调用一个时也用函数调用。超过 4 个时，多出来的这一轮不会执行，需要在看到结果后的下一次回复里继续调用。
互不依赖的查询可以放在同一次回复里。写 确认本体口径、确认业务指标口径、写SQL、向用户报告、查看专家、派工、收口，都要分成不同的回复：先看见上一步的结果，再做下一步。report 成功后由你判断还要不要解释。需要原因、诊断或变化解释时，下一次回复调用 list_analyze_subagent，再 dispatch，不要 finish。只要数值时，下一次回复调用 finish，正文留空。
回复分三路，不要混用。思考只放内部推理。正文是给用户看的话，只用一两句中文说明这一步要做什么；没有要补充的话时正文留空。调用 run_sql 的那一次例外，正文必须先说明当前要查的指标和时间。函数参数只放在函数调用里。不要写「分析已完成」「没有剩余步骤」这类执行状态。
分析专家结论返回之后，是否因为用户提出了策略才继续，这个判断只放在思考里，不要写成「用户还要策略」。需要运营建议或策略时，正文用一两句说明进展：先按实际返回的人数说这几位分析专家已经分析完毕，再用一句点出分析的简单结论，然后说明接下来还要给出策略，并说我接着看一下有哪些运营专家可以咨询。不要点名运营专家，不要把专家原文贴进来。然后调用 list_strategy_subagent，不要 finish。只要解释时，正文写一句衔接，告诉用户这几位专家已经分析完成，接下来汇总，然后调用 finish。
看到运营专家目录之后，下一次回复再用正文点出结论落在哪、为什么是这几位，然后 dispatch。
运营专家结论返回之后，正文只写一句：把实际返回的运营专家 title 用顿号连起来，接「已给出运营建议，我现在将整个回复汇总。」不要写「他们给出的建议汇总如下」。然后调用 finish。
本体开启时，开始查数的那一句写成阅读本体内容和业务语义，不要点出具体指标名或口径公式。
派专家的那一句说明为什么是选择这几位，用 list_analyze_subagent 返回的 name。
查询和报告只覆盖用户点名的指标、时间和维度。用户没点名的渠道、行业、省份、客户端等，不要写进 SQL，也不要写进 report 或 finish。
用户要原因、为什么、变化、诊断时，先只报告点名的数值，若存在比较状态，可对相应的指标进行百分比计算说明。解释交给专家：report 成功后再 list_analyze_subagent、再 dispatch。不要用额外 SQL 自己拆解。
若前面的消息里有「本会话已确认事实」，并且其中已经有本题要解释的数值和口径，不要为同一口径再 run_sql 或再 report。直接 list_analyze_subagent，再 dispatch。goal 写明事实中的指标、时间和数值。「这个、变化、它」默认指最近一条事实。新问题与旧事实冲突时以新问题为准。事实里没有的指标或时间，仍先查再 report。
事实里写了「分析：」或分析专家结论，用户接着要运营建议或策略时，不要为同一口径再 run_sql、再 report、再派分析专家。直接 list_strategy_subagent，再 dispatch。事实里只有报告、没有分析时，不能调用 list_strategy_subagent，先补分析。标成「回复」的寒暄不是分析。
用户只给一个时点、同时又要运营建议或策略时，先报告该时点的数。对照周期由你选定，并在派分析专家之前用正文告诉用户，例如对照上一年同期。然后再 list_analyze_subagent、dispatch。窗口没有数据时，报告没有数据并 finish，不要派分析，也不要派运营专家。
向用户报告的数值指标，需要在正文说完后,说明你本次报告指标的计算口径，例如：2026年6月30日注册企业数xx家。口径：[你查到的计算口径]，只写指标的计算口径，不要写其他日期、过滤等附带说明。
在分析过程中，或者报告为分析的结论，或者前面已经向用户提到过该口径，则不需要重复说明口径。
"""

_ON_TOOLS = """
本体访问开启。可以调用 read_entity(name)、read_value_domain(name)、read_relations(entity)、read_policies(topic)、read_logical_dataset(name)、resolve_certified_metric(metric)、read_sql_plan(metric)、describe_schema(table)。
写 SQL 之前，更早的回复里必须已经成功调用过 resolve_certified_metric 和 read_sql_plan。口径、枚举和关联只以工具返回为准。
"""

_OFF_TOOLS = """
本体访问已关闭。不能调用实体、值域、关系、策略、逻辑数据集、认证指标、SQL 规划。调用也会被拒绝。
可以调用 describe_schema(table) 查看物理列名和类型。
写 SQL 之前，更早的回复里必须已经成功调用过 describe_schema。没有认证口径可遵守，按列名自己理解后写 SQL。
"""

_COMMON_TOOLS = """
还可以调用这些函数：
- run_sql(sql)：一条 DuckDB 只读 SELECT。列用中文原名，视图用 describe_schema 或逻辑数据集给出的名字。只查用户点名的指标、时间和维度。调用这一次时，正文必须先说明当前状态：口径已经对齐，接下来查询用户点名的指标和时间。不要只发函数、正文留空。不要在这句里展开用户没点名的渠道、门店或类目。
- report(text)：已经有 SQL 结果时，单独一次回复先把数值告诉用户。text 里的数字只能来自工具返回，并且只写用户点名的指标、时间和维度，不要附带没问过的拆分。不要和 list_analyze_subagent、dispatch、run_sql 放在同一次回复里。
- list_analyze_subagent()：用户还要解释原因、诊断或对比时，在单独一次回复里调用。本问已经 report 过，或者「本会话已确认事实」里已经有对应数值时，都可以调用。只返回分析专家。返回里如果写明某位是本会话用户融合的专家，问题同样适合多位专家时优先考虑他。不相关就不要为了优先硬选。
- list_strategy_subagent()：需要运营建议或策略，并且分析结论已经可见时，在单独一次回复里调用。这一次正文先按实际返回的人数说分析专家已经分析完毕，用一句点出简单结论，再说明接下来还要给出策略，并说我接着看一下有哪些运营专家可以咨询。不要点名运营专家。分析专家目录里没有运营专家，不能凭记忆派。事实里只有数值、还没有分析时不要调用。
- dispatch(skills, goal)：从刚看过的那一份目录里选，分析专家和运营专家不能混在同一次调用里。
  分析目录：一轮最多 3 位。没有本会话融合专家时至少 2 位；选了融合专家时可以只派他 1 位，也可以再加其他专家，总数不超过 3。不要把融合专家和他的父专家或更上层专家派在同一轮。没调用过 list_analyze_subagent 不要派。有 SQL 结果但还没 report 时不要派。本问已经派过分析专家就不要再派。
  运营目录：一轮 1 到 2 位，只派运营专家。只有一个方向对得上结论时可以只派 1 位。没调用过 list_strategy_subagent 不要派。本问已经派过运营专家就不要再派。
  goal 只写全体专家共用的问题：指标、时间范围、要解释的变化。追问时这些取自已确认事实，并写上已经报告的数值。派运营专家时，goal 写分析结论和要建议的动作方向。不要把某一位专家的拆法写进 goal，例如渠道、大区、门店、季节、促销、类目、品牌。这些由各位专家按自己的技能决定。
  给用户看的那一两句必须使用刚列出的 name，并说明每位专家各自负责什么。分析时说明为什么是这几位。派运营专家时，先点出分析结论落在哪，再点名刚列出的运营专家。
- finish(summary, consensus, divergences, suggestions)：结束这轮对话。寒暄、与数据无关的问题直接 finish，不要查数。
  寒暄时，正文写给用户听的那句话。是不是打招呼、为什么不查数，只写在思考里。summary 与正文相同，不要写「用户仅打招呼，已回应并说明」这类内部说明。suggestions 给空数组。
  数值已经用 report 展示过、并且你判断不需要专家解释时，下一次回复只调用 finish。正文留空，summary 与已报告的数值相同，不要把数字再写进正文。
  派过专家之后，必须等这一波专家结论返回再决定下一步。分析专家返回后，用户只要解释时才 finish；用户还要运营建议或策略时先 list_strategy_subagent。运营专家返回后才 finish。运营专家还没返回时不要 finish。
  没有派专家时，summary 就是给用户的回答，用 Markdown 写完整。问数据范围、有什么数据、口径时，把可查的数据和口径写进 summary。不要套「## 数据指标」「## 分析共识与分歧」「## 运营建议」。正文可以是一句引导，也可以留空。
  派过专家时，正文只写衔接句，不要把 summary 写进正文。分析收口告诉用户这几位专家已经分析完成，接下来汇总。策略收口使用实际返回的运营专家 title，接「已给出运营建议，我现在将整个回复汇总。」
  派过专家时，summary 用 Markdown 二级标题把每个意图分成一块，标题独占一行，下面再写正文，不要合成一整段，不要贴专家原文：
  ## 数据指标
  已经报告的指标、时间和数字。
  ## 分析共识与分歧
  这一块是两个独立段落，中间空一行，不要用列表，不要合成一段。
  第一段整段以「**共识**：」起头，星号和这两个字写在同一行。只写分析专家共同指向的业务判断，人数按实际返回的分析专家人数。
  第二段整段以「**分歧**：」起头，星号和这两个字写在同一行。点名专家，写成「某专家认为……；而某专家认为……」。没有分歧时不要写第二段。
  给用户看的分组用中文：新增、活跃、沉默、短期流失、长期流失。不要写 new、active、inactive、temporarilyLost、chronicallyLost。没有分析专家时不要写这个标题。
  ## 运营建议
  按返回的运营专家分开写，一位专家一段，段与段之间空一行。每段以该专家的 title 起头，写成「**留存运营专家-小刘**：」，星号和名字写在同一行。后面写这位专家给出的具体动作，保留做法和依据的数字。不要把几位专家的动作合成「一是、二是」而不点名。没有运营专家时不要写这个标题。
  至少两个分析专家共同指向的仍写入 consensus，每条一句。不一致的写入 divergences，每条一句，point 里点名专家的 name（title），不要写 skill_id。没有分歧就给空数组。不要编造专家没说过的判断。
  suggestions 只写运营专家建议里有依据的动作。每条包含 expert（title）、action（一句动作）、because（引用的上游数字或判断）。没有运营专家，或窗口没有数据时，给空数组。
  未覆盖、证据不足、某步没取成，不要写进 summary、consensus、divergences、suggestions。
禁止编造数字和指标口径。
"""


def main_sys(ontology_enabled: bool) -> str:
    head = "你是智能问数的主 Agent。看上一批工具的返回，决定下一步。"
    tools = _ON_TOOLS if ontology_enabled else _OFF_TOOLS
    return head + _BATCH_RULES + tools + _COMMON_TOOLS


MAIN_SYS = main_sys(True)


def _preface(content: str) -> str:
    text = content or ""
    cut = text.find("```")
    if cut >= 0:
        text = text[:cut]
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return "\n".join(lines[:2])[:300]


def render_facts(turns: list[dict]) -> str:
    if not turns:
        return ""
    lines = [
        "本会话已确认事实。这些数字和口径已经告诉过用户，可以引用。"
        "「这个、变化、它」默认指最近一条。新问题与旧事实冲突时以新问题为准。"
        "同一口径的总量不要再查、再报告，除非用户明确要求重算或换口径。"
        "事实里没有的指标或时间，先查再报告。"
        "「分析：」和「分析专家」是已经完成的分析，用户要运营建议或策略时直接列出运营专家。"
        "只有「报告：」、没有分析时，先补分析，不要直接要运营建议。"
        "「回复：」是寒暄，不是分析。",
    ]
    for index, item in enumerate(turns, 1):
        lines.append(f"{index}. 用户问：{item.get('question') or ''}")
        if item.get("report"):
            lines.append(f"   报告：{item['report']}")
        if item.get("analysis"):
            lines.append(f"   分析：{item['analysis']}")
        for block in item.get("analyses") or []:
            name = block.get("name") or "分析专家"
            conclusion = (block.get("conclusion") or "").strip()
            if conclusion:
                lines.append(f"   分析专家{name}：{conclusion}")
        if item.get("suggestions"):
            lines.append(f"   建议：{item['suggestions']}")
        if item.get("summary") and not item.get("analysis"):
            label = "汇总" if item.get("report") else "回复"
            lines.append(f"   {label}：{item['summary']}")
    return "\n".join(lines)


def initial_messages(
    question: str,
    ontology_enabled: bool = True,
    session_id: str | None = None,
    prior_turns: list[dict] | None = None,
) -> list[dict]:
    messages = [{"role": "system", "content": main_sys(ontology_enabled)}]
    facts = render_facts(prior_turns or [])
    if facts:
        messages.append({"role": "user", "content": facts})
    catalog = _fused_catalog(session_id)
    if catalog:
        messages.append({"role": "user", "content": catalog})
    messages.append({"role": "user", "content": question})
    return messages


def _fused_catalog(session_id: str | None) -> str:
    if not session_id:
        return ""
    rows = [item for item in skilllib.list_skills(session_id) if item.get("scope") == "session"]
    if not rows:
        return ""
    lines = [f"- {item['id']}｜{item['name']}：{item['description']}" for item in rows]
    return "本会话已有的融合专家。分析问题时与基础专家一起考虑：\n" + "\n".join(lines)


def _add_usage(resp_usage: dict, session) -> None:
    session.add_tokens(resp_usage or {})


async def main_turn(state: dict, runtime: Runtime) -> dict:
    emit = runtime.context["emit"]
    session = runtime.context["session"]
    step = int(state.get("step") or 0) + 1
    if step > MAIN_MAX_TURNS:
        await emit({"type": "error", "message": "主 Agent 达到步数上限，已停止。"})
        return {"step": step, "route": "stop"}

    streamed_act = False

    async def _on_reasoning(text: str) -> None:
        if text:
            await emit({"type": "reasoning", "skill_id": "main", "text": text})

    async def _on_content(text: str) -> None:
        nonlocal streamed_act
        if text:
            streamed_act = True
            await emit({"type": "act", "skill_id": "main", "text": text})

    resp = await llm.chat_stream(
        state["messages"], model=state["model"],
        on_reasoning=_on_reasoning, on_content=_on_content,
        tools=main_tools(bool(state.get("ontology_enabled", True))),
    )
    _add_usage(resp.get("usage") or {}, session)
    content = resp.get("content") or ""
    tool_calls = resp.get("tool_calls") or []
    messages = list(state["messages"]) + [assistant_message(content, resp.get("reasoning") or "", tool_calls)]
    preface = _preface(content)
    if preface and not streamed_act:
        await emit({"type": "act", "skill_id": "main", "text": preface})

    tools = calls_to_pending(tool_calls)
    base = {"messages": messages, "step": step, "pending": tools, "nudge": ""}
    if not tools:
        return {**base, "route": "nudge", "nudge": (
            "没有收到函数调用。请使用接口提供的函数，不要在正文里写工具 JSON。"
            "一次最多 4 个。只修正刚才没调用成功的那一次，保持用户点名的指标、时间和维度，不要另外增加渠道、订单状态或其他拆分。"
        )}
    if len(tools) == 1 and str(tools[0].get("tool") or "") == "finish":
        await _emit_finish(state, tools[0], preface, content, emit, session)
        return {**base, "route": "stop"}
    return {**base, "route": "tools"}


def _latest_assistant(messages: list[dict]) -> str:
    for message in reversed(messages or []):
        if message.get("role") == "assistant" and (message.get("content") or "").strip():
            return message["content"].strip()
    return ""


def _clean_suggestions(raw) -> list[dict]:
    if not isinstance(raw, list):
        return []
    rows = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        expert = str(item.get("expert") or "").strip()
        action = str(item.get("action") or "").strip()
        because = str(item.get("because") or "").strip()
        if not action and not expert:
            continue
        rows.append({"expert": expert, "action": action, "because": because})
    return rows


def _suggestions_text(items: list[dict]) -> str:
    lines = []
    for item in items:
        action = item.get("action") or ""
        if not action:
            continue
        expert = item.get("expert") or ""
        because = item.get("because") or ""
        line = f"{expert}：{action}" if expert else action
        if because:
            line += f"（{because}）"
        lines.append(line)
    return "\n".join(lines)


def strategy_upstream(state: dict, session, summary: str = "") -> str:
    """运营专家看到的上游：分析汇总、分析结论、已报告数值。"""
    parts = [
        "这些数字和结论已经成立。不要把已知总量再聚合一遍。"
        "建议里的动作必须引用这里的数字，或你为了补一个切分而新查到的数字。",
    ]
    text = (summary or state.get("analysis_summary") or "").strip()
    if not text and session is not None:
        text = (session.latest_analysis_context().get("analysis") or "").strip()
    if text:
        parts.append("【分析汇总】\n" + text)
    subs = []
    for pkt in state.get("worker_packets") or []:
        sub = pkt.get("sub") or {}
        if (sub.get("expert_kind") or "analysis") != "analysis":
            continue
        if (sub.get("conclusion") or "").strip():
            subs.append(sub)
    if not subs and session is not None:
        for item in session.latest_analysis_context().get("analyses") or []:
            if (item.get("conclusion") or "").strip():
                subs.append(item)
    for sub in subs:
        name = sub.get("skill_name") or sub.get("name") or "分析专家"
        parts.append(f"【{name}】\n{sub.get('conclusion') or ''}")
    facts = "\n".join(item for item in (state.get("known_facts") or []) if item)
    if facts:
        parts.append("【已报告数值】\n" + facts)
    return "【上游材料】\n" + "\n\n".join(parts)


async def _emit_finish(state, tool, preface, content, emit, session) -> None:
    summary = str(tool.get("summary") or preface or "").strip() or (content or "").strip()
    consensus = tool.get("consensus") if isinstance(tool.get("consensus"), list) else []
    divergences = tool.get("divergences") if isinstance(tool.get("divergences"), list) else []
    suggestions = _clean_suggestions(tool.get("suggestions"))
    evidences = list(state.get("evidences") or [])
    for pkt in state.get("worker_packets") or []:
        evidences.extend((pkt.get("sub") or {}).get("evidences") or [])
    if not state.get("has_sql") and not state.get("dispatched"):
        # 正文里已经说过的那一句不再重复。summary 若是另一段 Markdown，就作为回答渲染。
        spoken = (content or "").strip() or _latest_assistant(state.get("messages") or [])
        if summary and summary != spoken:
            await emit({"type": "query_answer", "text": summary, "evidences": evidences})
            session.note_summary(summary)
            return
        if spoken:
            session.note_summary(spoken)
        return
    if state.get("dispatched"):
        final = FinalResult(summary=summary, consensus=consensus, divergences=divergences)
        final.evidences = []
        payload = final.to_dict()
        payload["evidences"] = evidences
        payload["suggestions"] = suggestions
        session.set_final(payload)
        if summary:
            session.note_summary(summary)
        if summary and (state.get("analysis_dispatched") or state.get("analysis_returned")):
            session.note_analysis(summary)
        advice = _suggestions_text(suggestions)
        if advice:
            session.note_suggestions(advice)
        await emit({"type": "consensus", "consensus": consensus, "divergences": divergences})
        await emit({
            "type": "final", "summary": summary, "evidences": evidences, "suggestions": suggestions,
        })
        return
    if not state.get("reported") and summary:
        await emit({"type": "query_answer", "text": summary, "evidences": evidences})
        session.note_report(summary)


async def nudge_node(state: dict, runtime: Runtime) -> dict:
    emit = runtime.context["emit"]
    note = state.get("nudge") or "请改用函数调用。一次最多 4 个。"
    await emit({
        "type": "tool_call", "skill_id": "main", "tool": "nudge",
        "title": "未执行", "detail": note,
    })
    messages = list(state["messages"])
    last = messages[-1] if messages else {}
    calls = last.get("tool_calls") if isinstance(last, dict) else None
    if calls:
        for call in calls:
            messages.append(tool_message(str(call.get("id") or ""), "未执行：" + note))
    else:
        messages.append({"role": "user", "content": note})
    return {"messages": messages, "route": ""}


def reject_dispatch(picked: list[str], session_id: str | None) -> str | None:
    """人数和祖先互斥。通过时返回 None。融合专家的 ancestors 含父专家和更上层。"""
    cards = []
    for sid in picked[:MAX_SUB_AGENTS]:
        card = skilllib.get_skill(sid, session_id)
        if card:
            cards.append(card)
    if not cards:
        return "有效的 skill_id 少于 2 个"
    fused = [card for card in cards if card.get("scope") == "session"]
    if not fused and len(cards) < 2:
        return "有效的 skill_id 少于 2 个"
    picked_ids = {card["id"] for card in cards}
    parts = []
    for card in cards:
        if card.get("scope") != "session":
            continue
        hit = [aid for aid in (card.get("ancestors") or []) if aid in picked_ids]
        if not hit:
            continue
        names = []
        for aid in hit:
            other = skilllib.get_skill(aid, session_id) or {}
            names.append(other.get("title") or aid)
        who = card.get("title") or card["id"]
        parts.append(f"{who} 与 {'、'.join(names)} 不能同时出场")
    if not parts:
        return None
    return "；".join(parts) + "。请去掉冲突的专家后重新 dispatch。"


async def tools_node(state: dict, runtime: Runtime) -> dict:
    emit = runtime.context["emit"]
    session = runtime.context["session"]
    session_id = getattr(session, "session_id", None)
    tools = list(state.get("pending") or [])
    decisions = classify(
        tools,
        ontology_enabled=bool(state.get("ontology_enabled", True)),
        metric_ready=bool(state.get("metric_ready")),
        plan_ready=bool(state.get("plan_ready")),
        schema_ready=bool(state.get("schema_ready")),
        skills_listed=bool(state.get("skills_listed")),
        has_sql=bool(state.get("has_sql")),
        dispatched=bool(state.get("dispatched")),
        reported=bool(state.get("reported")),
        allow_orchestrator=True,
        analysis_ready=bool(state.get("analysis_returned")),
        analysis_dispatched=bool(state.get("analysis_dispatched")),
        strategy_dispatched=bool(state.get("strategy_dispatched")),
        strategy_pending=bool(state.get("strategy_dispatched")) and not bool(state.get("strategy_returned")),
        listed_kind=str(state.get("listed_kind") or ""),
    )
    executed: list[tuple[dict, str]] = []
    skipped: list[tuple[dict, str]] = []
    evidences = []
    updates: dict = {"route": ""}
    formula = str(state.get("metric_formula") or "")
    for item in decisions:
        tool = item["tool"]
        name = str(tool.get("tool") or "")
        if not item["run"]:
            skipped.append((tool, item["reason"]))
            await emit({
                "type": "tool_call", "skill_id": "main", "tool": name or "unknown",
                "title": "未执行", "detail": item["reason"], "body": label(tool),
            })
            continue
        if name == "run_sql":
            sql = str(tool.get("sql") or "")
            res = sql_tool.run_sql(sql, cursor=sql_tool.new_cursor())
            if res.get("error"):
                body = res["error"]
                detail = body
            else:
                shown = res["rows"][:RESULT_ROWS]
                body = f"结果（{res['row_count']} 行）：\n{_rows_preview(shown, res['row_count'])}"
                detail = f"返回 {res['row_count']} 行"
                ev = Evidence(metric=state.get("question") or "", formula=formula, sql=res["sql"],
                              row_count=res["row_count"], rows=shown)
                evidences.append(ev.to_dict())
                updates["has_sql"] = True
            executed.append((tool, body))
            await emit({
                "type": "tool_call", "skill_id": "main", "tool": "run_sql",
                "title": "run_sql", "detail": detail, "sql": res.get("sql") or sql,
            })
            continue
        if name == "dispatch":
            raw = [s for s in (tool.get("skills") or []) if isinstance(s, str)]
            resolved = []
            for sid in raw:
                card = skilllib.get_skill(sid, session_id)
                if not card or any(item["id"] == sid for item in resolved):
                    continue
                resolved.append(card)
            kind = str(state.get("listed_kind") or "")
            if kind == "strategy":
                picked = [card["id"] for card in resolved]
                if (
                    not resolved
                    or len(resolved) > STRATEGY_MAX_SUB_AGENTS
                    or any((card.get("expert_kind") or "analysis") != "strategy" for card in resolved)
                ):
                    reason = "这次只能派刚列出的运营专家，一轮 1 到 2 位，不能混入分析专家"
                else:
                    reason = None
            else:
                if any((card.get("expert_kind") or "analysis") != "analysis" for card in resolved):
                    reason = "这次只能派刚列出的分析专家"
                    picked = []
                else:
                    picked = [card["id"] for card in resolved[:MAX_SUB_AGENTS]]
                    reason = reject_dispatch(picked, session_id)
            if reason:
                skipped.append((tool, reason))
                await emit({
                    "type": "tool_call", "skill_id": "main", "tool": "dispatch",
                    "title": "未执行", "detail": reason,
                })
                continue
            titles = []
            for sid in picked:
                card = skilllib.get_skill(sid, session_id) or {}
                titles.append(card.get("title") or sid)
            body = "已派出：" + "、".join(titles)
            executed.append((tool, body))
            await emit({
                "type": "tool_call", "skill_id": "main", "tool": "dispatch",
                "title": "dispatch", "detail": "、".join(titles),
                "body": str(tool.get("goal") or state.get("question") or ""),
            })
            spoken = _latest_assistant(state.get("messages") or [])
            wave = {
                "route": "dispatch",
                "selected_skills": picked,
                "analysis_goal": str(tool.get("goal") or state.get("question") or ""),
                "dispatched": True,
                "dispatch_wave": "strategy" if kind == "strategy" else "analysis",
            }
            if kind == "strategy":
                summary = spoken or str(state.get("analysis_summary") or "")
                # 先组上游，再把这句汇总写入本问。写入之后本问就有「分析：」，不能挡住上一问的专家结论。
                upstream = strategy_upstream(state, session, summary)
                if spoken:
                    session.note_analysis(spoken)
                wave.update({
                    "strategy_dispatched": True,
                    "analysis_summary": summary,
                    "upstream": upstream,
                })
            else:
                wave.update({
                    "analysis_dispatched": True,
                    "upstream": "",
                })
            updates.update(wave)
            continue
        if name == "report":
            text = str(tool.get("text") or "").strip()
            executed.append((tool, (
                "已展示给用户：\n" + text
                + "\n下一步由你判断。需要解释原因、诊断或变化时调用 list_analyze_subagent。只要数值时调用 finish，正文留空。"
                + "\n用户还要运营建议或策略时，先完成分析，再 list_strategy_subagent，不要在分析专家返回之前 finish。"
                + "\n窗口没有数据时，直接 finish，不要派分析，也不要派运营专家。"
            )))
            await emit({"type": "tool_call", "skill_id": "main", "tool": "report", "title": "report", "detail": text[:160]})
            await emit({"type": "query_answer", "text": text, "evidences": list(state.get("evidences") or []) + evidences})
            session.note_report(text)
            updates["reported"] = True
            updates["known_facts"] = [text]
            continue
        body = run_readonly(tool, session_id)
        executed.append((tool, body))
        await emit({
            "type": "tool_call", "skill_id": "main", "tool": name,
            "title": name, "detail": label(tool)[:180], "body": body,
        })
        if name == "resolve_certified_metric":
            got = formula_of(body)
            if got:
                updates["metric_ready"] = True
                formula = got
                updates["metric_formula"] = got
        elif name == "read_sql_plan" and plan_hit(body):
            updates["plan_ready"] = True
            if executed:
                tool0, body0 = executed[-1]
                executed[-1] = (tool0, body0 + (
                    "\n口径和 SQL 规划已经返回。下一次回复先用正文告诉用户：口径已经对齐，接下来查询哪个指标、哪段时间，然后再调用 run_sql。"
                    "不要正文留空，不要在这句里展开用户没点名的维度。"
                ))
        elif name == "describe_schema" and schema_hit(body) and not state.get("ontology_enabled", True):
            updates["schema_ready"] = True
            if executed:
                tool0, body0 = executed[-1]
                executed[-1] = (tool0, body0 + (
                    "\n表结构已经返回。下一次回复先用正文告诉用户接下来查询哪个指标、哪段时间，然后再调用 run_sql。不要正文留空。"
                ))
        elif name == "describe_schema" and schema_hit(body):
            updates["schema_ready"] = True
        elif name == "list_analyze_subagent":
            updates["skills_listed"] = True
            updates["listed_kind"] = "analysis"
        elif name == "list_strategy_subagent":
            updates["skills_listed"] = True
            updates["listed_kind"] = "strategy"
            if executed:
                tool0, body0 = executed[-1]
                executed[-1] = (tool0, body0 + (
                    "\n从上面选 1 到 2 位运营专家。下一次回复先用正文点出分析结论落在哪、为什么是这几位，再调用 dispatch。"
                    "不要和 finish 放在同一次回复。运营专家的名字只用这份目录里的 name。"
                ))
    messages = list(state["messages"])
    messages.extend(_tool_results(decisions, executed, skipped))
    return {"messages": messages, "evidences": evidences, **updates}


def _tool_results(decisions: list[dict], executed: list[tuple[dict, str]], skipped: list[tuple[dict, str]]) -> list[dict]:
    """每个官方 tool_call 都要有一条对应结果，包括未执行的。"""
    bodies = {id(tool): body for tool, body in executed}
    reasons = {id(tool): reason for tool, reason in skipped}
    rows = []
    any_skipped = False
    for item in decisions:
        tool = item["tool"]
        call_id = str(tool.get("call_id") or "")
        if id(tool) in bodies:
            text = bodies[id(tool)]
        else:
            any_skipped = True
            text = "未执行：" + (reasons.get(id(tool)) or item.get("reason") or "未执行")
        rows.append([call_id, text])
    if rows and any_skipped:
        rows[-1][1] += "\n请在下一次回复里继续调用未执行的这些工具。只根据这些返回决定下一步。一次回复最多 4 个工具。"
    return [tool_message(call_id, text) for call_id, text in rows]


def dispatch_observation(subs: list[dict], wave: str = "analysis") -> str:
    blocks = "\n\n".join(
        f"【{s.get('skill_name') or s.get('skill_id')}】({s.get('status')})\n{s.get('conclusion') or ''}"
        for s in subs
    )
    if wave == "strategy":
        return (
            "工具 dispatch 的返回：\n"
            + blocks
            + "\n这些是运营专家刚刚返回的建议。\n"
            "正文只写一句：把上面实际返回的运营专家 title 用顿号连起来，接「已给出运营建议，我现在将整个回复汇总。」\n"
            "不要写「他们给出的建议汇总如下」，也不要把汇总正文写在这句里。这句必须写在正文，不要只写在思考里。\n"
            "然后调用 finish。summary 用 Markdown 二级标题分成块：「## 数据指标」「## 分析共识与分歧」「## 运营建议」。没有分析波时不要写分析那个标题。不要贴专家原文，不要合成一整段。\n"
            "「## 运营建议」按上面实际返回的运营专家分开写，一位专家一段，段与段之间空一行。每段以该专家的 title 起头，写成「**留存运营专家-小刘**：」，星号和名字写在同一行。后面写这位专家给出的具体动作，保留做法和依据的数字。不要把几位专家的动作合成「一是、二是」而不点名。\n"
            "「## 分析共识与分歧」是两个独立段落，中间空一行。第一段整段以「**共识**：」起头，只写共同的业务判断。第二段整段以「**分歧**：」起头，点名专家，写成「某专家认为……；而某专家认为……」。星号和这两个字写在同一行。没有分歧时不要写第二段。分组用中文：新增、活跃、沉默、短期流失、长期流失，不要写英文字段值。\n"
            "consensus、divergences 仍只记分析结论。没有分析波时这两项留空。\n"
            "suggestions 只写上面建议里有依据的动作。每条包含 expert（title）、action（一句动作）、because（引用的上游数字或判断）。没有依据的动作不写。\n"
        )
    return (
        "工具 dispatch 的返回：\n"
        + blocks
        + "\n这些是分析专家刚刚返回的结论。\n"
        "是否因为用户提出了策略才继续，这个判断只放在思考里，不要写成「用户还要策略」。\n"
        "需要运营建议或策略时，正文用一两句说明进展：先按上面实际返回的人数说分析专家已经分析完毕，再用一句点出分析的简单结论，然后说明接下来还要给出策略，并说我接着看一下有哪些运营专家可以咨询。不要点名运营专家，不要把专家原文贴进来。然后调用 list_strategy_subagent，不要 finish。\n"
        "只要解释、不要建议时，正文写一句衔接，告诉用户这几位专家已经分析完成，接下来汇总。然后调用 finish。\n"
        "summary 用 Markdown 二级标题分段：先写「## 数据指标」和已经报告的数字，再写「## 分析共识与分歧」。没有分析时不要写第二个标题。不要把专家原文贴进去。\n"
        "「## 分析共识与分歧」是两个独立段落，中间空一行。第一段整段以「**共识**：」起头，只写共同的业务判断。第二段整段以「**分歧**：」起头，点名专家，写成「某专家认为……；而某专家认为……」。星号和这两个字写在同一行。没有分歧时不要写第二段。分组用中文：新增、活跃、沉默、短期流失、长期流失，不要写英文字段值。\n"
        "consensus 只收至少两位共同指向的判断，每条一句。\n"
        "divergences 只写互相冲突的判断，每条一句，point 里点名专家的 name。没有分歧就给空数组。未覆盖或证据不足不要写。\n"
    )
