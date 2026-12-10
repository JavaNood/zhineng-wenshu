"""会话存储：内存为主，落盘 JSON 快照供回看。

一次打开页面直到刷新或关闭是一个会话。每一问仍新开一张图。
最近几条已确认事实留在 turns 里，下一问带给模型。
融合技能留在 skills/_session/<session_id>/。
"""
from __future__ import annotations
import json
import time
import uuid
from pathlib import Path
from ..config import RUNTIME_DIR

TURN_KEEP = 4


def _turn_filled(item: dict) -> bool:
    return bool(
        (item.get("report") or "").strip()
        or (item.get("summary") or "").strip()
        or (item.get("analysis") or "").strip()
        or (item.get("suggestions") or "").strip()
        or item.get("analyses")
    )


def _has_analysis(item: dict) -> bool:
    return bool((item.get("analysis") or "").strip() or item.get("analyses"))


class Session:
    def __init__(self, question: str, model: str, ontology_enabled: bool = True):
        self.session_id = uuid.uuid4().hex[:12]
        self.question = question
        self.model = model
        self.ontology_enabled = ontology_enabled
        self.created = time.time()
        self.events: list[dict] = []
        self.plan: dict | None = None
        self.sub_results: list[dict] = []
        self.final: dict | None = None
        self.tokens = {"prompt": 0, "completion": 0, "total": 0}
        self.turn_tokens = {"prompt": 0, "completion": 0, "total": 0}
        self.pending: str | None = None
        self.reply: dict | None = None
        self.ask: dict | None = None
        self.turns: list[dict] = []
        self.memory_gen = 0
        self._open_turn()

    def begin_question(self, question: str, model: str, ontology_enabled: bool) -> None:
        """同一会话的下一问。清掉这一问的过程，保留融合专家和已确认事实。"""
        self.question = question
        self.model = model
        self.ontology_enabled = ontology_enabled
        self.events = []
        self.plan = None
        self.sub_results = []
        self.final = None
        self.turn_tokens = {"prompt": 0, "completion": 0, "total": 0}
        self.pending = "question"
        self.reply = None
        self.ask = None
        self._open_turn()
        self._persist()

    def _open_turn(self) -> None:
        self.turns.append({
            "question": self.question,
            "report": "",
            "summary": "",
            "analysis": "",
            "suggestions": "",
            "analyses": [],
            "gen": self.memory_gen,
        })
        self._trim_turns()

    def cut_memory(self) -> None:
        """知识编译开关切换后，切换前的事实不再传给后面的问题。"""
        self.memory_gen += 1
        self._persist()

    def _visible_turns(self) -> list[dict]:
        gen = self.memory_gen
        return [item for item in self.turns if item.get("gen", 0) == gen]

    def _trim_turns(self) -> None:
        filled = [item for item in self.turns if _turn_filled(item)]
        current = self.turns[-1] if self.turns else None
        kept = filled[-TURN_KEEP:]
        if current is not None and current not in kept:
            kept.append(current)
        self.turns = kept

    def note_report(self, text: str) -> None:
        body = (text or "").strip()
        if not body:
            return
        if not self.turns:
            self._open_turn()
        self.turns[-1]["report"] = body
        self._trim_turns()
        self._persist()

    def note_summary(self, text: str) -> None:
        body = (text or "").strip()
        if not body:
            return
        if not self.turns:
            self._open_turn()
        self.turns[-1]["summary"] = body
        self._trim_turns()
        self._persist()

    def note_analysis(self, text: str) -> None:
        body = (text or "").strip()
        if not body:
            return
        if not self.turns:
            self._open_turn()
        self.turns[-1]["analysis"] = body
        self._trim_turns()
        self._persist()

    def note_analyses(self, items: list[dict]) -> None:
        if not self.turns:
            self._open_turn()
        self.turns[-1]["analyses"] = list(items or [])
        self._trim_turns()
        self._persist()

    def note_suggestions(self, text: str) -> None:
        body = (text or "").strip()
        if not body:
            return
        if not self.turns:
            self._open_turn()
        self.turns[-1]["suggestions"] = body
        self._trim_turns()
        self._persist()

    def prior_facts(self) -> list[dict]:
        filled = [item for item in self._visible_turns() if _turn_filled(item)]
        return filled[-TURN_KEEP:]

    def has_prior_analysis(self) -> bool:
        """只认分析汇总或分析专家结论。寒暄回复不算。"""
        return any(_has_analysis(item) for item in self._visible_turns())

    def latest_analysis_context(self) -> dict:
        for item in reversed(self._visible_turns()):
            if _has_analysis(item):
                return item
        return {}

    def latest_report(self) -> str:
        for item in reversed(self.prior_facts()):
            if item.get("report"):
                return item["report"]
        return ""

    def add_event(self, ev: dict) -> None:
        ev = {"t": time.time(), **ev}
        self.events.append(ev)
        self._persist()

    def _persist(self) -> None:
        path = RUNTIME_DIR / f"{self.session_id}.json"
        data = {
            "session_id": self.session_id,
            "question": self.question,
            "model": self.model,
            "ontology_enabled": self.ontology_enabled,
            "created": self.created,
            "plan": self.plan,
            "events": self.events,
            "sub_results": self.sub_results,
            "final": self.final,
            "tokens": self.tokens,
            "turn_tokens": self.turn_tokens,
            "ask": self.ask,
            "turns": self.turns,
            "memory_gen": self.memory_gen,
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")

    def set_plan(self, plan: dict) -> None:
        self.plan = plan
        self._persist()

    def add_sub_result(self, r: dict) -> None:
        self.sub_results.append(r)
        self._persist()

    def set_final(self, final: dict) -> None:
        self.final = final
        self._persist()

    def set_ask(self, ask: dict | None) -> None:
        self.ask = ask
        self._persist()

    def add_tokens(self, usage: dict) -> None:
        for k in ("prompt", "completion", "total"):
            amount = usage.get(k, 0) or 0
            self.tokens[k] = self.tokens.get(k, 0) + amount
            self.turn_tokens[k] = self.turn_tokens.get(k, 0) + amount
        self._persist()

    def snapshot(self) -> dict:
        return {
            "session_id": self.session_id,
            "question": self.question,
            "model": self.model,
            "ontology_enabled": self.ontology_enabled,
            "plan": self.plan,
            "events": self.events,
            "sub_results": self.sub_results,
            "final": self.final,
            "tokens": self.tokens,
            "turn_tokens": self.turn_tokens,
            "ask": self.ask,
            "turns": self.turns,
            "memory_gen": self.memory_gen,
        }


_STORE: dict[str, Session] = {}


def create_session(question: str, model: str, ontology_enabled: bool = True) -> Session:
    s = Session(question, model, ontology_enabled)
    s.pending = "question"
    _STORE[s.session_id] = s
    return s


def get_session(session_id: str) -> Session | None:
    return _STORE.get(session_id)


def drop_session(session_id: str) -> None:
    _STORE.pop(session_id, None)
    path = RUNTIME_DIR / f"{session_id}.json"
    if path.exists():
        path.unlink()


def live_session_ids() -> set[str]:
    return set(_STORE)
