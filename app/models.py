from __future__ import annotations
from pydantic import BaseModel, Field
from typing import Optional


class QueryRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=2048)
    confirm: Optional[str] = Field(
        None, description="审批指纹：带上表示确认执行此前冻结的 SQL 计划（多 Agent 链路）"
    )


class SQLWriteRequest(BaseModel):
    """写入请求：必须显式 confirm，且服务端 SQL_WRITE_ENABLED=true 才会执行。"""
    sql: str = Field(..., min_length=1, max_length=8192)
    confirm: bool = False


class SQLRollbackRequest(BaseModel):
    """按 audit_id 回滚一次 UPDATE / DELETE。"""
    audit_id: str = Field(..., min_length=1, max_length=32)
    confirm: bool = False


class SQLResult(BaseModel):
    sql: str
    explanation: str
    data: list[dict] = []
    columns: list[str] = []


class AnalysisResult(BaseModel):
    question: str
    sql: str
    summary: str
    insight: str
    recommendation: str
    data: list[dict] = []
    latency_ms: float = 0
    tokens_used: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # 节点级执行轨迹：供评测中台按真实阶段展示状态、耗时与 token。
    steps: list[dict] = []