"""语义查询接口：受控计划 + 人工确认。

和 /api/query 的区别：
- /api/query 是「一句话 → 模型写 SQL → 直接执行」，适合探索；
- /api/nlsql 是「一句话 → 受控计划 → 用户确认 → 参数化执行」，适合对口径有要求的场景。

两条链路互不影响，原接口保持不动。
"""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from loguru import logger
from pydantic import BaseModel, Field

from app.nlsql.semantic import workflow
from app.nlsql.semantic.catalog import CATALOG
from app.nlsql.semantic.types import Session

router = APIRouter(prefix="/api/nlsql", tags=["Semantic NL2SQL"])


class StartRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2048)


class RevisionRequest(BaseModel):
    revision: Optional[int] = None


class MessageRequest(RevisionRequest):
    text: str = Field(..., min_length=1, max_length=2048)


class ChoiceRequest(RevisionRequest):
    metric: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None


def _load(session_id: str) -> Session:
    try:
        return workflow.get_session(session_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    except workflow.SessionUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


def _reply(
    session_id: str,
    action: str,
    *,
    expected_revision: Optional[int] = None,
    **payload,
) -> Session:
    try:
        return workflow.reply(
            session_id, action, expected_revision=expected_revision, **payload
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="会话不存在或已过期")
    except workflow.SessionUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))
    except workflow.SessionStateError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except workflow.SessionConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:  # noqa: BLE001 —— 没有挂起中的确认卡时不能提交回执
        logger.warning("回执被拒绝 [{}]: {}", action, exc)
        raise HTTPException(status_code=409, detail=f"当前状态不接受该操作：{exc}")


@router.get("/choices")
def read_choices():
    """澄清卡可选的指标口径；other 表示“都不是，重新描述”。"""
    choices = {key: metric.get("name", key) for key, metric in CATALOG.metrics.items()}
    choices["other"] = "都不是，重新描述"
    return choices


@router.post("/session", response_model=Session)
def create_session(request: StartRequest):
    """新建会话，推进到确认卡 / 澄清卡 / 拒绝。"""
    try:
        return workflow.start_session(request.question)
    except workflow.SessionUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.get("/session/{session_id}", response_model=Session)
def read_session(session_id: str):
    return _load(session_id)


@router.post("/session/{session_id}/message", response_model=Session)
def send_message(session_id: str, request: MessageRequest):
    """在澄清/确认卡上补充一句话，重新规划。"""
    return _reply(
        session_id,
        "message",
        expected_revision=request.revision,
        text=request.text,
    )


@router.post("/session/{session_id}/choice", response_model=Session)
def choose(session_id: str, request: ChoiceRequest):
    """点选补齐缺失字段，保留原有分组与城市。"""
    return _reply(
        session_id,
        "choice",
        expected_revision=request.revision,
        choice=request.model_dump(exclude={"revision"}),
    )


@router.post("/session/{session_id}/confirm", response_model=Session)
def confirm(session_id: str, request: Optional[RevisionRequest] = None):
    """确认计划并执行（只有这一步会真正查库）。"""
    return _reply(
        session_id,
        "confirm",
        expected_revision=request.revision if request else None,
    )


@router.post("/session/{session_id}/regenerate", response_model=Session)
def regenerate(session_id: str, request: Optional[RevisionRequest] = None):
    """计划不对，让模型重来。"""
    return _reply(
        session_id,
        "regenerate",
        expected_revision=request.revision if request else None,
    )


@router.post("/session/{session_id}/cancel", response_model=Session)
def cancel(session_id: str, request: Optional[RevisionRequest] = None):
    return _reply(
        session_id,
        "cancel",
        expected_revision=request.revision if request else None,
    )
