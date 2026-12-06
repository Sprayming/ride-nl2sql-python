"""通用 Agent 评测核心：Schema、注册表、断言和执行器。"""

from .schema import AgentRun, CheckResult
from .registry import get_adapter, get_agent_spec, list_agents

__all__ = ["AgentRun", "CheckResult", "get_adapter", "get_agent_spec", "list_agents"]
