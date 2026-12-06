"""项目内各 Agent 的评测适配器。"""

from __future__ import annotations

import asyncio

from .schema import AgentRun


def _run_async(awaitable):
    return asyncio.run(awaitable)


class BaseAdapter:
    def __init__(self, name: str):
        self.name = name

    def run(self, case: dict) -> AgentRun:  # pragma: no cover - 抽象入口
        raise NotImplementedError


class SingleAgentAdapter(BaseAdapter):
    def run(self, case: dict) -> AgentRun:
        from app.api.query import natural_language_query
        from app.models import QueryRequest

        try:
            result = _run_async(natural_language_query(QueryRequest(question=case["question"])))
        except Exception as exc:  # noqa: BLE001 —— 失败也要保留已执行节点的 steps
            return AgentRun(
                agent=self.name,
                case_id=case["case_id"],
                output={"error": str(exc)},
                trace=["single_agent"],
                steps=list(getattr(exc, "steps", [])),
                stage="error",
                error=str(exc),
            )
        output = result.model_dump() if hasattr(result, "model_dump") else dict(result)
        return AgentRun(
            agent=self.name,
            case_id=case["case_id"],
            output=output,
            trace=["single_agent"],
            steps=output.get("steps") or output.get("step_trace") or [],
            tokens_used=int(output.get("tokens_used") or 0),
        )


class MultiAgentAdapter(BaseAdapter):
    def run(self, case: dict) -> AgentRun:
        from app import llm_usage
        from app.agent.orchestrator import MultiAgentOrchestrator

        # 每个 case 独立编排器，避免共享记忆把上一题数据带入下一题
        orchestrator = MultiAgentOrchestrator()

        async def run_with_usage():
            # 在同一 Task 上下文里 reset/read：asyncio.run 的 Task 会复制 context，
            # 在外部读写 ContextVar 拿不到子任务内的累加值。
            llm_usage.reset()
            output = await orchestrator.process(case["question"])
            return output, llm_usage.summary()

        result, usage = _run_async(run_with_usage())
        trace = (
            result.get("result", {}).get("execution_trace")
            or result.get("agents_used")
            or []
        )
        return AgentRun(
            agent=self.name,
            case_id=case["case_id"],
            output=result,
            trace=list(trace),
            steps=result.get("steps") or result.get("step_trace") or [],
            stage=result.get("stage", "done"),
            error=result.get("error"),
            tokens_used=int(usage["total_tokens"]),
        )


class SQLAgentAdapter(BaseAdapter):
    def run(self, case: dict) -> AgentRun:
        from app import llm_usage
        from app.agent.agents import SQLAgent
        from app.agent.base import Message, MessageType, SharedMemory

        memory = SharedMemory()
        memory.set("current_plan", {"question": case["question"]})
        agent = SQLAgent(memory)
        message = Message(
            sender="eval",
            receiver="SQLAgent",
            msg_type=MessageType.TASK,
            content={"task": case["question"], "context": memory.get_all()},
        )
        async def run_with_usage():
            # 同上：contextvar 的写入必须和读取在同一个 Task 上下文内。
            llm_usage.reset()
            reply = await agent.process(message)
            return reply, llm_usage.summary()

        response, usage = _run_async(run_with_usage())
        output = response.content if response else {}
        is_error = bool(response and response.msg_type == MessageType.ERROR)
        return AgentRun(
            agent=self.name,
            case_id=case["case_id"],
            output=output,
            trace=[response.sender] if response else [],
            steps=list(getattr(agent, "steps", [])),
            stage="error" if is_error else "done",
            error=output.get("error") if is_error else None,
            tokens_used=int(usage["total_tokens"]),
        )


class AnalysisAgentAdapter(BaseAdapter):
    def run(self, case: dict) -> AgentRun:
        from app.agent.agents import AnalysisAgent
        from app.agent.base import Message, MessageType, SharedMemory

        fixture = case.get("input") or {}
        data = fixture.get("data", [])
        memory = SharedMemory()
        memory.set("current_plan", {"question": case["question"]})
        memory.set("sql_result", {"data": data, "row_count": len(data)})
        agent = AnalysisAgent(memory)
        message = Message(
            sender="eval",
            receiver="AnalysisAgent",
            msg_type=MessageType.TASK,
            content={"task": "分析 SQL 结果", "context": memory.get_all()},
        )
        response = _run_async(agent.process(message))
        output = response.content if response else {}
        is_error = bool(response and response.msg_type == MessageType.ERROR)
        return AgentRun(
            agent=self.name,
            case_id=case["case_id"],
            output=output,
            trace=[response.sender] if response else [],
            steps=list(getattr(agent, "steps", [])),
            stage="error" if is_error else "done",
            error=output.get("error") if is_error else None,
        )


class ReportAgentAdapter(BaseAdapter):
    def run(self, case: dict) -> AgentRun:
        from app.agent.agents import ReportAgent
        from app.agent.base import Message, MessageType, SharedMemory

        fixture = case.get("input") or {}
        sql_result = fixture.get("sql_result", {})
        analysis_result = fixture.get("analysis_result", {})
        memory = SharedMemory()
        memory.set("current_plan", {"question": case["question"]})
        memory.set("sql_result", sql_result)
        memory.set("analysis_result", analysis_result)
        agent = ReportAgent(memory)
        message = Message(
            sender="eval",
            receiver="ReportAgent",
            msg_type=MessageType.TASK,
            content={"task": "生成分析报告", "context": memory.get_all()},
        )
        response = _run_async(agent.process(message))
        output = response.content if response else {}
        is_error = bool(response and response.msg_type == MessageType.ERROR)
        return AgentRun(
            agent=self.name,
            case_id=case["case_id"],
            output=output,
            trace=[response.sender] if response else [],
            steps=list(getattr(agent, "steps", [])),
            stage="error" if is_error else "done",
            error=output.get("error") if is_error else None,
        )
