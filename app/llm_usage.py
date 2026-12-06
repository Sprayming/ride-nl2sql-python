"""请求级 LLM token 用量采集（评测中台成本统计用）。

一次请求内可能有多次模型调用（SQL 生成、结果解读、建议生成、语义规划），
这里用 ContextVar 在同一请求上下文内累加 usage，请求结束时读取汇总：
    llm_usage.reset()
    ... 各阶段内部调用 llm_usage.record(response.usage)
    usage = llm_usage.summary()
"""

from __future__ import annotations

import contextvars
from typing import Any

_EMPTY = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0, "calls": 0}
_STATE: contextvars.ContextVar[dict | None] = contextvars.ContextVar("llm_usage", default=None)


def reset() -> None:
    """请求开始时清零；同一上下文后续的 record 都会累加到这里。"""
    _STATE.set(dict(_EMPTY))


def record(usage: Any) -> None:
    """记录一次模型调用的 usage；usage 缺失时只累加调用次数。"""
    state = _STATE.get()
    if state is None:
        state = dict(_EMPTY)
        _STATE.set(state)
    state["calls"] += 1
    if usage is None:
        return
    prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
    completion = int(getattr(usage, "completion_tokens", 0) or 0)
    total = int(getattr(usage, "total_tokens", 0) or (prompt + completion))
    state["prompt_tokens"] += prompt
    state["completion_tokens"] += completion
    state["total_tokens"] += total


def summary() -> dict:
    """返回当前请求的累计用量副本。"""
    state = _STATE.get()
    return dict(state) if state else dict(_EMPTY)
