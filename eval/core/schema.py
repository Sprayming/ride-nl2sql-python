"""所有 Agent 共用的运行结果结构。"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any


@dataclass
class AgentRun:
    agent: str
    case_id: str
    output: dict[str, Any] = field(default_factory=dict)
    trace: list[str] = field(default_factory=list)
    # 节点级执行轨迹：[{name, status, duration_ms, error}]
    steps: list[dict[str, Any]] = field(default_factory=list)
    stage: str = "done"
    error: str | None = None
    latency_ms: float = 0.0
    tokens_used: int = 0

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CheckResult:
    name: str
    category: str
    passed: bool
    detail: str = ""

    def to_dict(self) -> dict:
        return asdict(self)
