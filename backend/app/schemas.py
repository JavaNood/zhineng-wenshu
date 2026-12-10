"""内部数据结构：证据、子结论、汇聚结果。"""
from __future__ import annotations
from dataclasses import dataclass, field
from typing import Any

from .config import RESULT_ROWS


@dataclass
class Evidence:
    """可回溯证据：指标定义 / SQL / 结果快照 / 口径公式。"""
    metric: str = ""
    formula: str = ""
    sql: str = ""
    window: str = ""
    rows: list[dict[str, Any]] = field(default_factory=list)
    row_count: int = 0

    def to_dict(self) -> dict:
        return {
            "metric": self.metric,
            "formula": self.formula,
            "sql": self.sql,
            "window": self.window,
            "row_count": self.row_count,
            "rows": self.rows[:RESULT_ROWS],
        }


@dataclass
class SubResult:
    skill_id: str
    skill_name: str
    conclusion: str
    evidences: list[Evidence] = field(default_factory=list)
    status: str = "done"          # done / error / truncated
    note: str = ""
    expert_kind: str = "analysis"

    def to_dict(self) -> dict:
        return {
            "skill_id": self.skill_id,
            "skill_name": self.skill_name,
            "conclusion": self.conclusion,
            "status": self.status,
            "note": self.note,
            "expert_kind": self.expert_kind or "analysis",
            "evidences": [e.to_dict() for e in self.evidences],
        }


@dataclass
class FinalResult:
    summary: str = ""
    consensus: list[dict] = field(default_factory=list)
    divergences: list[dict] = field(default_factory=list)
    evidences: list[Evidence] = field(default_factory=list)
    tokens: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "summary": self.summary,
            "consensus": self.consensus,
            "divergences": self.divergences,
            "evidences": [e.to_dict() for e in self.evidences],
            "tokens": self.tokens,
        }
