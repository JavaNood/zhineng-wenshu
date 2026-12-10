"""给前端三个资料面板用的只读内容：原始表预览、已编译知识、技能介绍。"""
from __future__ import annotations

from .config import DATA_DIR
from .db import new_cursor
from .ontology.loader import load_domains, load_entities, load_policies, load_relations
from .semantic.loader import load_metrics, load_plans
from .skills.loader import load_session_skills, load_skills
from .tools.sql_tool import run_sql

PREVIEW_CAP = 100

TABLES = (
    {
        "id": "enterprise_day",
        "label": "企业日表",
        "file": "fact_企业日.csv",
        "note": "一家企业一天，dt 为 yyyyMMdd",
    },
    {
        "id": "user_day",
        "label": "用户日表",
        "file": "fact_用户日.csv",
        "note": "一个用户一天，dt 为 yyyy-MM-dd",
    },
)


def list_tables() -> list[dict]:
    return [dict(item) for item in TABLES]


_STATS: dict[str, tuple[str, int]] = {}


def _size_label(num_bytes: int) -> str:
    mb = num_bytes / (1024 * 1024)
    if mb >= 10:
        return f"{round(mb)}MB"
    text = f"{mb:.1f}".rstrip("0").rstrip(".")
    return f"{text}MB"


def _table_stats(table_id: str, filename: str) -> tuple[str, int]:
    cached = _STATS.get(table_id)
    if cached:
        return cached
    path = DATA_DIR / filename
    size = _size_label(path.stat().st_size) if path.is_file() else ""
    counted = run_sql(f"SELECT COUNT(*) AS n FROM {table_id}", cursor=new_cursor())
    rows = counted.get("rows") or []
    total = int(rows[0]["n"]) if rows and not counted.get("error") else 0
    _STATS[table_id] = (size, total)
    return _STATS[table_id]


def preview_table(table_id: str) -> dict | None:
    known = {item["id"]: item for item in TABLES}
    meta = known.get(table_id)
    if not meta:
        return None
    result = run_sql(f"SELECT * FROM {table_id} LIMIT {PREVIEW_CAP}", cursor=new_cursor())
    if result.get("error"):
        return {**meta, "columns": [], "rows": [], "shown": 0, "cap": PREVIEW_CAP, "error": result["error"]}
    columns = result["columns"]
    rows = []
    for record in result["rows"]:
        cells = []
        for name in columns:
            text = "" if record.get(name) is None else str(record.get(name))
            cells.append(text if len(text) <= 180 else text[:180] + "…")
        rows.append(cells)
    size, total = _table_stats(table_id, meta["file"])
    return {
        **meta,
        "columns": columns,
        "rows": rows,
        "shown": len(rows),
        "cap": PREVIEW_CAP,
        "size_label": size,
        "row_count": total,
    }


def _entity_card(entity: dict) -> dict:
    return {
        "name": entity.get("name"),
        "grain": entity.get("grain") or "",
        "description": entity.get("description") or "",
        "identifier": entity.get("identifier") or "",
        "attributes": [
            {"name": attr.get("name"), "desc": attr.get("desc") or ""}
            for attr in entity.get("attributes") or []
        ],
        "policies": list(entity.get("policy_refs") or []),
    }


def knowledge_pack() -> dict:
    return {
        "entities": [_entity_card(item) for item in load_entities()],
        "relations": [
            {
                "id": item.get("id"),
                "from": item.get("from"),
                "to": item.get("to"),
                "type": item.get("type") or "",
            }
            for item in load_relations()
        ],
        "domains": [
            {
                "name": item.get("name"),
                "entity": item.get("entity"),
                "attribute": item.get("attribute"),
                "closed": bool(item.get("closed")),
                "values": list(item.get("values") or []),
            }
            for item in load_domains()
        ],
        "policies": [
            {"id": item.get("id"), "summary": item.get("summary") or "", "text": item.get("text") or ""}
            for item in load_policies()
        ],
        "metrics": [
            {
                "code": item.get("code"),
                "name": item.get("name"),
                "kind": item.get("kind") or "",
                "expression": item.get("expression") or item.get("formula") or "",
                "unit": item.get("unit") or "",
                "synonyms": list(item.get("synonyms") or []),
                "dataset": item.get("dataset") or "",
            }
            for item in load_metrics()
        ],
        "plans": [
            {
                "metric": item.get("metric"),
                "dataset": item.get("dataset") or "",
                "time_column": item.get("time_column") or "",
                "fanout": item.get("fanout") or "",
            }
            for item in load_plans()
        ],
    }


def _skill_card(card: dict) -> dict:
    return {
        "id": card.get("id"),
        "title": card.get("title") or card.get("name") or "",
        "description": card.get("description") or "",
        "trigger": card.get("trigger") or "",
        "expert_role": card.get("expert_role") or "",
        "instructions": card.get("instructions") or "",
        "expert_kind": card.get("expert_kind") or "analysis",
        "scope": card.get("scope") or "base",
    }


def skill_catalog(session_id: str | None = None) -> dict:
    base = [_skill_card(card) for card in load_skills().values()]
    analysis = sorted(
        [item for item in base if item["expert_kind"] != "strategy"],
        key=lambda item: item["title"],
    )
    strategy = sorted(
        [item for item in base if item["expert_kind"] == "strategy"],
        key=lambda item: item["title"],
    )
    fused = []
    if session_id:
        fused = [_skill_card(card) for card in load_session_skills(session_id).values()]
    return {"analysis": analysis, "strategy": strategy, "fused": fused}
