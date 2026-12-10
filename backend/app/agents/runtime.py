"""单次运行的上下文：LangGraph context 传递 emit 和 session。"""
from __future__ import annotations
from typing import Any, TypedDict


class GraphContext(TypedDict):
    emit: Any
    session: Any
