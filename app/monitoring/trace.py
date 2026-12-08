"""请求级 trace id。

一次请求进来时由中间件生成（或沿用上游 X-Trace-Id），之后日志、响应头、
写入审计都读同一个值，便于把散落在各处的记录串成一条链路。
"""

from __future__ import annotations

import contextvars
import sys
import uuid

from loguru import logger

_trace_id: contextvars.ContextVar[str] = contextvars.ContextVar("trace_id", default="-")

LOG_FORMAT = (
    "<green>{time:HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{extra[trace_id]}</cyan> | "
    "<level>{message}</level>"
)


def new_trace_id() -> str:
    """生成 16 位十六进制 trace id。"""
    return uuid.uuid4().hex[:16]


def get_trace_id() -> str:
    """取当前请求的 trace id；不在请求上下文时返回 "-"。"""
    return _trace_id.get()


def set_trace_id(value: str) -> contextvars.Token:
    return _trace_id.set(value)


def reset_trace_id(token: contextvars.Token) -> None:
    _trace_id.reset(token)


def _patch_record(record: dict) -> None:
    # 所有日志自动带上当前 trace_id；不在请求内时补 "-"，避免格式化缺键报错
    record["extra"].setdefault("trace_id", _trace_id.get())


def install_trace_logging() -> None:
    """把默认日志输出换成带 trace_id 的格式；重复调用会重建，不会叠加处理器。"""
    logger.remove()
    logger.configure(patcher=_patch_record)
    logger.add(sys.stderr, format=LOG_FORMAT, level="DEBUG")
