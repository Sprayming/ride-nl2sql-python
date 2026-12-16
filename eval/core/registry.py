"""Agent 注册表：新增 Agent 只需注册适配器和数据集。"""

from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DATASETS = ROOT / "eval" / "datasets"

_SPECS = {
    "nl2sql_semantic": {
        "description": "受控语义 NL2SQL 工作流",
        "dataset": ROOT / "eval" / "nl2sql" / "evaluation_set.json",
        "delegated": True,
        "llm": "optional",
    },
    "single_agent": {
        "description": "单 Agent 受控取数链路（语义计划 → 编译执行）",
        "dataset": DATASETS / "single_agent.json",
        "llm": "required_for_live",
    },
    "multi_agent": {
        "description": "SQL + Analysis + Report 多 Agent 编排",
        "dataset": DATASETS / "multi_agent.json",
        "llm": "required_for_live",
    },
    "sql_agent": {
        "description": "SQLAgent 单体能力",
        "dataset": DATASETS / "sql_agent.json",
        "llm": "required_for_live",
    },
    "analysis_agent": {
        "description": "AnalysisAgent 单体分析能力",
        "dataset": DATASETS / "analysis_agent.json",
        "llm": "not_required",
    },
    "report_agent": {
        "description": "ReportAgent 单体报告能力",
        "dataset": DATASETS / "report_agent.json",
        "llm": "not_required",
    },
}


def list_agents() -> list[str]:
    return list(_SPECS)


def get_agent_spec(name: str) -> dict:
    if name not in _SPECS:
        raise KeyError(f"未注册的 Agent: {name}")
    return dict(_SPECS[name])


def get_adapter(name: str):
    """延迟导入，避免所有适配器在 CLI 启动时初始化外部客户端。"""
    from . import adapters

    mapping = {
        "single_agent": adapters.SingleAgentAdapter,
        "multi_agent": adapters.MultiAgentAdapter,
        "sql_agent": adapters.SQLAgentAdapter,
        "analysis_agent": adapters.AnalysisAgentAdapter,
        "report_agent": adapters.ReportAgentAdapter,
    }
    if name not in mapping:
        raise KeyError(f"Agent {name} 没有通用适配器")
    return mapping[name](name)
