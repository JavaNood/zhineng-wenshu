"""官方 function calling 的工具定义，以及 tool_calls 和内部工具字典的转换。"""
from __future__ import annotations
import json
import uuid

from .batch import normalize_tool


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _str(description: str) -> dict:
    return {"type": "string", "description": description}


_KNOWLEDGE = [
    _fn("read_entity", "按实体名读取属性和标识。", {"name": _str("实体名")}, ["name"]),
    _fn("read_value_domain", "按值域名读取枚举或取值来源。", {"name": _str("值域名")}, ["name"]),
    _fn("read_relations", "按实体读取允许的关系。", {"entity": _str("实体名")}, ["entity"]),
    _fn("read_policies", "按主题读取策略正文。", {"topic": _str("策略主题")}, ["topic"]),
    _fn("read_logical_dataset", "读取逻辑数据集的列、类型和粒度。", {"name": _str("逻辑数据集或视图名")}, ["name"]),
    _fn(
        "resolve_certified_metric",
        "把自然语言指标对齐认证指标，返回口径。",
        {"metric": _str("用户点名的指标名")},
        ["metric"],
    ),
    _fn(
        "read_sql_plan",
        "读取指标的 SQL 规划约束。不返回可执行 SQL。",
        {"metric": _str("用户点名的指标名")},
        ["metric"],
    ),
]

_SCHEMA = _fn(
    "describe_schema",
    "读取视图别名、来源文件、列名和类型。",
    {"table": _str("视图名，可空")},
    [],
)

_SQL = _fn(
    "run_sql",
    "执行一条 DuckDB 只读 SELECT。只查用户点名的指标、时间和维度。",
    {"sql": _str("一条 SELECT。列用中文原名。")},
    ["sql"],
)

_REPORT = _fn(
    "report",
    "把已经查到的数值告诉用户。只写用户点名的指标、时间和维度，不要附带没问过的拆分。",
    {"text": _str("给用户看的数值答案，数字只能来自工具返回")},
    ["text"],
)

_LIST = _fn("list_analyze_subagent", "列出分析专家。不含运营专家。", {}, [])

_LIST_STRATEGY = _fn(
    "list_strategy_subagent",
    "列出运营专家。只在本问分析专家已经返回，或已确认事实里已经有分析汇总时调用。不返回分析专家，也不返回融合专家。",
    {},
    [],
)

_DISPATCH = _fn(
    "dispatch",
    "从刚列出的目录里派专家。分析目录一轮最多 3 位，没有本会话融合专家时至少 2 位；选了融合专家时可以只派 1 位。"
    "不要把融合专家和他的父专家或更上层专家派在同一轮。"
    "运营目录一轮 1 到 2 位，只能派运营专家。两种目录不能混在同一次调用里。有 SQL 结果时必须先 report。",
    {
        "skills": {"type": "array", "items": {"type": "string"}, "description": "skill_id 列表"},
        "goal": _str("全体专家共用的问题，只含用户点名的指标、时间和要解释的变化。不要写渠道、大区、门店、季节、类目、品牌等某一位专家的拆法。"),
    },
    ["skills", "goal"],
)

_FINISH = _fn(
    "finish",
    "结束这轮对话。没有派专家时，summary 是给用户的 Markdown 回答，按问题直接写。派过专家时，summary 才用二级标题：## 数据指标、## 分析共识与分歧、## 运营建议，没有的意图不要写对应标题。consensus、divergences 只记分析结论。suggestions 记录有依据的运营动作，没有运营专家时给空数组。",
    {
        "summary": _str("给用户看的 Markdown。没有派专家时按问题直接写，问数据范围就把可查的数据和口径写完整，不要套固定标题。派过专家时才分段：## 数据指标、## 分析共识与分歧、## 运营建议。没有的意图不要写对应标题。不要贴专家原文。「## 分析共识与分歧」是两个独立段落，中间空一行。第一段整段以「**共识**：」起头，只写共同的业务判断。第二段整段以「**分歧**：」起头，点名专家，写成某专家认为什么、而另一位专家认为什么。星号和这两个字写在同一行。没有分歧时不要写第二段。分组用中文：新增、活跃、沉默、短期流失、长期流失，不要写英文字段值。不要用列表。「## 运营建议」按运营专家分开写，一位专家一段，段与段之间空一行。每段以该专家的 title 起头，写成「**留存运营专家-小刘**：」，星号和名字写在同一行，后面写这位专家的具体动作和依据的数字。不要合成「一是、二是」而不点名。"),
        "suggestions": {
            "type": "array",
            "description": "运营建议。没有运营专家时给空数组。每条都要能指回上游数字或判断。",
            "items": {
                "type": "object",
                "properties": {
                    "expert": _str("运营专家的 title"),
                    "action": _str("一句可以执行的动作"),
                    "because": _str("这句动作引用的上游数字或判断"),
                },
                "required": ["expert", "action", "because"],
            },
        },
        "consensus": {
            "type": "array",
            "description": "至少两个专家共同指向的判断",
            "items": {
                "type": "object",
                "properties": {
                    "point": _str("判断"),
                    "support": {"type": "array", "items": {"type": "string"}},
                },
            },
        },
        "divergences": {
            "type": "array",
            "description": "专家结论互相冲突的地方",
            "items": {
                "type": "object",
                "properties": {
                    "point": _str("分歧"),
                    "why": _str("原因"),
                    "pending": _str("待复核"),
                },
            },
        },
    },
    ["summary"],
)


def main_tools(ontology_enabled: bool) -> list[dict]:
    head = _KNOWLEDGE if ontology_enabled else []
    return head + [_SCHEMA, _SQL, _REPORT, _LIST, _LIST_STRATEGY, _DISPATCH, _FINISH]


def worker_tools(ontology_enabled: bool) -> list[dict]:
    head = _KNOWLEDGE if ontology_enabled else []
    return head + [_SCHEMA, _SQL]


def query_tools() -> list[dict]:
    return [_SQL]


def assistant_message(content: str, reasoning: str, tool_calls: list[dict] | None) -> dict:
    """带 tools 的后续请求必须带回 reasoning_content。"""
    msg = {
        "role": "assistant",
        "content": content or "",
        "reasoning_content": reasoning or "",
    }
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


def tool_message(call_id: str, content: str) -> dict:
    return {"role": "tool", "tool_call_id": call_id, "content": content}


def _loads(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str) or not raw.strip():
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return data if isinstance(data, dict) else {}


def calls_to_pending(tool_calls: list[dict] | None) -> list[dict]:
    """把官方 tool_calls 收成批处理用的工具字典，并保留 call_id。"""
    pending = []
    for index, call in enumerate(tool_calls or []):
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        name = str(fn.get("name") or "")
        args = _loads(fn.get("arguments"))
        call_id = str(call.get("id") or f"call_{index}_{uuid.uuid4().hex[:8]}")
        tool = normalize_tool({"tool": name, **args})
        if not isinstance(tool, dict):
            tool = {"tool": name}
        tool["tool"] = str(tool.get("tool") or name)
        tool["call_id"] = call_id
        for key in ("skills", "consensus", "divergences", "suggestions"):
            value = tool.get(key)
            if isinstance(value, str) and value.strip()[:1] in "[{":
                try:
                    tool[key] = json.loads(value)
                except json.JSONDecodeError:
                    pass
        pending.append(tool)
    return pending
