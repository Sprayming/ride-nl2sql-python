"""语义层的数据类型。

    Plan / Evidence / Decision / Choice / Reply / Sql / Session

区别只有领域字段：category（品类）换成 city（城市）。
所有字段都可序列化——会话要整体进 checkpoint，不能依赖 Python 对象身份。
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field


class Plan(BaseModel):
    """受控计划：模型只能决定「查什么指标、按哪些维度分组、哪段时间、哪些城市/品类/运费区」。"""

    metric: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None
    dimensions: List[str] = Field(default_factory=list)
    city: Optional[str] = None
    cities: Optional[List[str]] = None
    # 品类筛选（virtual / physical）与运费区筛选（free / normal / remote），
    # 只对目录里声明了 filterColumns 的指标生效。
    category: Optional[str] = None
    freight_zone: Optional[str] = None
    end_inclusive: Optional[bool] = None


class Evidence(BaseModel):
    """模型给出的原话依据：第几条用户消息里的哪一段连续原文。"""

    message: int
    quote: str


class Decision(BaseModel):
    """模型的一次结构化决策。"""

    status: str = "reject"
    reason: str = ""
    missing_fields: List[str] = Field(default_factory=list)
    plan: Optional[Plan] = None
    tables: List[str] = Field(default_factory=list)
    evidence: Dict[str, List[Evidence]] = Field(default_factory=dict)


class Choice(BaseModel):
    """用户在澄清卡上的点选结果。"""

    metric: Optional[str] = None
    start: Optional[str] = None
    end: Optional[str] = None


class Sql(BaseModel):
    """编译产物：文本 + 参数，用户值永远不拼进字符串。"""

    text: str
    params: List[Any] = Field(default_factory=list)


class Session(BaseModel):
    """一次查询会话的完整状态，整体进出 checkpoint。"""

    id: str
    stage: str = "pending"
    reason: str = ""
    revision: int = 0
    executions: int = 0
    messages: List[str] = Field(default_factory=list)
    decision: Optional[Decision] = None
    choice: Choice = Field(default_factory=Choice)
    warnings: List[str] = Field(default_factory=list)
    stage_since: float = 0.0
    rows: List[List[Any]] = Field(default_factory=list)
    columns: List[str] = Field(default_factory=list)
    sql: Optional[str] = None
    params: List[Any] = Field(default_factory=list)
    elapsed_ms: float = 0.0
    # 本会话累计消耗的 token（规划节点按 llm_usage 前后差值累加）。
    # 评测中台按这个字段统计单题成本，避免只看时延不看钱。
    tokens: int = 0
    # 节点级执行轨迹：每个图节点记录 name/status/duration_ms/error/stage。
    # 评测中台按这份轨迹判断节点是否真的执行、耗时和失败点。
    node_trace: List[Dict[str, Any]] = Field(default_factory=list)
