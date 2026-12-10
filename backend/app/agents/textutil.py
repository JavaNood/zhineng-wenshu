"""从模型回复里抽取结论块和 JSON。"""
from __future__ import annotations
import json
import re


def _extract_json(text: str) -> dict | list:
    """从 LLM 输出中提取 JSON（容忍 ```json 包裹与前后说明）。"""
    if not text:
        return {}
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", text)
    cand = m.group(1) if m else text
    cand = cand.strip()
    try:
        return json.loads(cand)
    except json.JSONDecodeError:
        # 截取首个 { 到最后一个 }
        a, b = cand.find("{"), cand.rfind("}")
        if a != -1 and b != -1:
            try:
                return json.loads(cand[a:b + 1])
            except json.JSONDecodeError:
                return {}
    return {}


def _extract_block(text: str, tag: str) -> str | None:
    m = re.search(rf"```{tag}\s*([\s\S]*?)```", text or "")
    return m.group(1).strip() if m else None


def _rows_preview(rows: list[dict], total: int | None = None) -> str:
    if not rows:
        return "(空结果)"
    cols = list(rows[0].keys())
    out = [" | ".join(cols)]
    for r in rows:
        out.append(" | ".join(str(r.get(c, "")) for c in cols))
    text = "\n".join(out)
    n = len(rows) if total is None else total
    if n > len(rows):
        text += f"\n共 {n} 行，这里展示前 {len(rows)} 行，还有 {n - len(rows)} 行没有展示。"
    return text
