"""分析专家入口：先计划，再在执行里调用共享查数工具。"""
from __future__ import annotations
from ..schemas import SubResult
from ..skills import loader as skilllib
from .plan_execute import run_plan_execute


async def run_skill_worker(
    skill_id: str,
    goal: str,
    question: str,
    model: str,
    emit,
    cursor,
    known_facts: str = "",
    ontology_enabled: bool = True,
    session_id: str | None = None,
    upstream: str = "",
):
    card = skilllib.get_skill(skill_id, session_id)
    local_usage = {"prompt": 0, "completion": 0, "total": 0}
    if not card:
        return SubResult(skill_id=skill_id, skill_name=skill_id,
                         conclusion=f"未找到 Skill {skill_id}", status="error"), local_usage

    skill_name = card.get("title", card["name"])
    return await run_plan_execute(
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
        expert_kind=card.get("expert_kind") or "analysis",
        upstream=upstream,
    )
