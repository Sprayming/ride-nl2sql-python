"""查询工作流：模型规划 → 程序校验 → 人工确认 → 编译执行。

对照小哲电商的 Workflow.java：

    planner ──(checking)──> plan_validation ──(confirm/clarify)──> human_feedback
      ↑                                                                  │
      └────────(pending: 用户改口)──────────────────────────────────────┤
                                                                         ├─(approved)→ sql_execute → END
                                                                         └─(chosen)  → plan_validation

和 ride 原来的单 Agent 链路最大的区别：图里没有「模型直接执行 SQL」这条边，
执行节点只接受 approved 状态，且只执行编译器产出的参数化语句。
"""

from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, TypedDict

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, StateGraph
from langgraph.types import Command, interrupt
from loguru import logger

from app.config import settings
from app import llm_usage
from app.nlsql.semantic import compiler, executor, query_rules, redis_runtime
from app.nlsql.semantic.errors import (
    SessionConflictError,
    SessionStateError,
    SessionUnavailableError,
)
from app.nlsql.semantic.planner import safe_interpret
from app.nlsql.semantic.types import Choice, Session

SESSION_DB = Path(__file__).resolve().parents[3] / "data" / "nlsql_sessions.db"


class GraphState(TypedDict):
    """图状态只有一个字段，整段会话替换式更新（对应小哲的 ReplaceStrategy）。"""

    session: Dict[str, Any]


def _traced(name: str):
    """给图节点包一层节点级埋点，写入 Session.node_trace。

    - interrupt 暂停节点记为 waiting，不算失败；
    - 正常返回但 stage=error 记为 error，并带上原因；
    - 抛出异常的节点会先落 error 再继续抛出，保持原有错误语义。
    """

    def decorator(fn):
        def wrapped(state: GraphState) -> Dict[str, Any]:
            session = Session.model_validate(state["session"])
            started = time.perf_counter()
            status, error = "ok", ""
            try:
                result = fn(state)
                session = Session.model_validate(result["session"])
                if session.stage == "error":
                    status, error = "error", session.reason
            except Exception as exc:  # noqa: BLE001 —— 埋点不能吞掉原始异常
                interrupted = type(exc).__name__ in ("GraphInterrupt", "Interrupt")
                status = "waiting" if interrupted else "error"
                error = "" if interrupted else str(exc)
                raise
            finally:
                session.node_trace.append({
                    "name": name,
                    "status": status,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    "error": error,
                    "stage": session.stage,
                })
            return {"session": session.model_dump()}

        return wrapped

    return decorator


@_traced("semantic_parse")
def _planner_node(state: GraphState) -> Dict[str, Any]:
    session = Session.model_validate(state["session"])
    # 用调用前后的全局累计差值，得到本次规划实际消耗的 token。
    # llm_usage 是进程级计数器，这里只做增量累加，不 reset（reset 会干扰 /api/query）。
    tokens_before = llm_usage.summary()["total_tokens"]
    session.decision = safe_interpret(session)
    session.tokens += llm_usage.summary()["total_tokens"] - tokens_before
    session.stage = "checking"
    return {"session": session.model_dump()}


@_traced("plan_validation")
def _plan_validation_node(state: GraphState) -> Dict[str, Any]:
    session = Session.model_validate(state["session"])
    try:
        query_rules.check(session)
    except Exception as exc:  # noqa: BLE001 —— 模型决策结构非法时不让整张图崩
        logger.warning("计划校验异常: {}", exc)
        session.stage = "error"
        session.reason = str(exc)
    if session.stage == "review":
        session.stage = "confirm"
    if session.stage in ("confirm", "clarify"):
        session.stage_since = time.time()
    return {"session": session.model_dump()}


@_traced("gate")
def _gate_node(state: GraphState) -> Dict[str, Any]:
    """锁内只推进到这里；模型调用和 SQL 执行在锁外由第二次 resume 完成。"""
    session = Session.model_validate(state["session"])
    interrupt({"stage": session.stage, "gate": True})
    return {"session": session.model_dump()}


@_traced("human_feedback")
def _human_feedback_node(state: GraphState) -> Dict[str, Any]:
    """确认/澄清卡：只有 API 明确提交后，图才继续。

    对应小哲的 HumanFeedbackNode + InterruptableAction：
    stage 为 confirm / clarify 时挂起，等待前端提交 confirm / choice / message。
    """
    session = Session.model_validate(state["session"])
    if session.stage in ("clarify", "confirm"):
        decision = session.decision
        reply = interrupt(
            {
                "stage": session.stage,
                "reason": session.reason,
                "missing_fields": list(decision.missing_fields) if decision else [],
                "plan": decision.plan.model_dump() if decision and decision.plan else None,
                "session": session.model_dump(),
            }
        )
        _apply_reply(session, reply or {})
    return {"session": session.model_dump()}


def _apply_reply(session: Session, reply: Dict[str, Any]) -> None:
    action = reply.get("action")
    if action == "confirm":
        session.stage = "approved"
    elif action == "choice":
        query_rules.choose(session, Choice.model_validate(reply.get("choice") or {}))
    elif action == "message":
        text = str(reply.get("text") or "").strip()
        if not text:
            raise ValueError("消息不能为空")
        # 与小哲一致：把上一次点选带进上下文，避免模型重新猜测已确认的口径
        if session.choice.metric is not None or session.choice.start is not None:
            session.messages.append(f"此前本人选择的口径和日期：{session.choice.model_dump_json()}")
        session.choice = Choice()
        session.messages.append(text)
        session.stage = "pending"
    elif action == "regenerate":
        session.stage = "pending"
    elif action == "cancel":
        session.stage = "cancelled"
        session.reason = reply.get("reason") or "用户取消"
    else:
        raise ValueError(f"未知的回执动作：{action}")
    # 每次用户回执都推进版本号：前端拿旧版本提交时会被拒（乐观锁）
    session.revision += 1
    session.stage_since = time.time()


@_traced("sql_execute")
def _sql_execute_node(state: GraphState) -> Dict[str, Any]:
    session = Session.model_validate(state["session"])
    if session.stage != "approved":
        raise RuntimeError("confirmation required")

    started = time.perf_counter()
    try:
        plan = session.decision.plan if session.decision else None
        if plan is None:
            raise ValueError("缺少计划")
        sql = compiler.compile_plan(plan)
        rows, columns = executor.execute(sql.text, sql.params)
        session.sql = sql.text
        session.params = sql.params
        session.rows = rows
        session.columns = columns
        session.executions += 1
        session.stage = "done"
        session.reason = f"已执行，返回 {len(rows)} 行"
    except Exception as exc:  # noqa: BLE001 —— 执行失败落成 error 阶段，前端可重试
        session.stage = "error"
        session.reason = f"数据库执行失败：{exc}"
    session.stage_since = time.time()
    session.elapsed_ms = round((time.perf_counter() - started) * 1000, 2)
    return {"session": session.model_dump()}


def _after_planner(state: GraphState) -> str:
    session = Session.model_validate(state["session"])
    return "plan_validation" if session.stage == "checking" else END


def _after_validation(state: GraphState) -> str:
    session = Session.model_validate(state["session"])
    return "human_feedback" if session.stage in ("confirm", "clarify") else END


def _after_feedback(state: GraphState) -> str:
    session = Session.model_validate(state["session"])
    return {
        "approved": "gate",
        "pending": "gate",
        "chosen": "plan_validation",
    }.get(session.stage, END)


def _after_gate(state: GraphState) -> str:
    session = Session.model_validate(state["session"])
    return {
        "approved": "sql_execute",
        "pending": "planner",
    }.get(session.stage, END)


def build_graph(checkpointer: Optional[Any] = None):
    """构建并编译状态图；测试可注入 MemorySaver，线上用 SqliteSaver。"""
    builder = StateGraph(GraphState)
    builder.add_node("planner", _planner_node)
    builder.add_node("plan_validation", _plan_validation_node)
    builder.add_node("human_feedback", _human_feedback_node)
    builder.add_node("gate", _gate_node)
    builder.add_node("sql_execute", _sql_execute_node)

    builder.set_entry_point("planner")
    builder.add_conditional_edges(
        "planner", _after_planner, {"plan_validation": "plan_validation", END: END}
    )
    builder.add_conditional_edges(
        "plan_validation", _after_validation, {"human_feedback": "human_feedback", END: END}
    )
    builder.add_conditional_edges(
        "human_feedback",
        _after_feedback,
        {"gate": "gate", "planner": "planner", "plan_validation": "plan_validation", END: END},
    )
    builder.add_conditional_edges(
        "gate",
        _after_gate,
        {"sql_execute": "sql_execute", "planner": "planner", END: END},
    )
    builder.add_edge("sql_execute", END)
    return builder.compile(checkpointer=checkpointer or MemorySaver())


_GRAPH = None
_GRAPH_LOCK = threading.Lock()


def _check_reply(session: Session, action: str, expected_revision: Optional[int]) -> None:
    """提交前先把版本、阶段和动作校验收紧，避免推进到错误节点。"""
    if expected_revision is not None and expected_revision != session.revision:
        raise SessionConflictError("确认卡已过期，请刷新后重试")
    if session.stage not in ("confirm", "clarify"):
        raise SessionConflictError("当前会话没有待处理的确认卡")
    if action == "confirm" and session.stage != "confirm":
        raise SessionStateError("澄清卡不能直接确认")
    if action == "choose" and session.stage != "clarify":
        raise SessionStateError("当前不是澄清卡")


def _build_saver():
    """优先 Redis checkpoint；配置了 Redis 且不允许降级时 fail closed。"""
    client = redis_runtime.get_redis()
    if client is not None:
        try:
            return redis_runtime.RedisSessionSaver(client)
        except Exception as exc:  # noqa: BLE001 —— saver 初始化失败按配置处理
            if redis_runtime.redis_required():
                raise SessionUnavailableError(f"Redis checkpoint 初始化失败：{exc}") from exc
            logger.warning("Redis checkpoint 初始化失败，回退 SQLite: {}", exc)

    if redis_runtime.redis_required():
        raise SessionUnavailableError("Redis 不可用，已拒绝降级到 SQLite checkpoint")

    from langgraph.checkpoint.sqlite import SqliteSaver

    SESSION_DB.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(SESSION_DB), check_same_thread=False)
    return SqliteSaver(conn)


_SAVER = None


def get_graph():
    """进程内单例；checkpoint 默认落 Redis，未配置 Redis 时落 SQLite。"""
    global _GRAPH, _SAVER
    with _GRAPH_LOCK:
        if _GRAPH is None:
            _SAVER = _build_saver()
            _GRAPH = build_graph(_SAVER)
        return _GRAPH


def _refresh_saver(session_id: str) -> None:
    """多实例下从 Redis 拉取最新 checkpoint；本地锁模式无需刷新。"""
    if _SAVER is not None and hasattr(_SAVER, "refresh"):
        _SAVER.refresh(session_id)


def _config(session_id: str) -> Dict[str, Any]:
    return {"configurable": {"thread_id": session_id}}


def start_session(question: str) -> Session:
    """新建会话并推进到第一个挂起点（确认卡 / 澄清卡 / 结束）。"""
    question = (question or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    session = Session(id=uuid.uuid4().hex, messages=[question])
    graph = get_graph()
    graph.invoke({"session": session.model_dump()}, _config(session.id))
    return get_session(session.id, refresh=False)


def get_session(session_id: str, *, refresh: bool = True) -> Session:
    graph = get_graph()
    if refresh:
        _refresh_saver(session_id)
    values = graph.get_state(_config(session_id)).values
    if not values or "session" not in values:
        raise KeyError(session_id)
    return Session.model_validate(values["session"])


def _is_stale_transient(session: Session) -> bool:
    """approved/pending 是锁外执行阶段；卡太久说明上次请求已经异常退出。"""
    if session.stage not in ("approved", "pending"):
        return False
    return bool(
        session.stage_since
        and time.time() - session.stage_since > settings.session_stale_seconds
    )


def _mark_error(session_id: str, exc: Exception) -> None:
    """锁外执行抛异常时，把会话落成 error，避免永久卡在 pending/approved。"""
    try:
        with redis_runtime.session_lock(session_id):
            graph = get_graph()
            _refresh_saver(session_id)
            session = get_session(session_id, refresh=False)
            session.stage = "error"
            session.reason = f"执行失败：{exc}"
            session.stage_since = time.time()
            graph.update_state(_config(session_id), {"session": session.model_dump()})
    except Exception as mark_exc:  # noqa: BLE001 —— 标记失败不能覆盖原始异常
        logger.error("会话 {} 标记 error 失败: {}", session_id, mark_exc)


def reply(
    session_id: str,
    action: str,
    *,
    expected_revision: Optional[int] = None,
    **payload: Any,
) -> Session:
    """提交一次用户回执：confirm / choice / message / regenerate / cancel。

    锁内只做版本校验、阶段迁移和 checkpoint 落盘；模型调用与 SQL 执行在
    锁外完成。并发提交同一张卡时，后到的请求会拿到 409，而不是重复查询。
    """
    graph = get_graph()
    with redis_runtime.session_lock(session_id):
        _refresh_saver(session_id)
        session = get_session(session_id, refresh=False)
        if _is_stale_transient(session):
            session.stage = "error"
            session.reason = "上次操作超时，请重新提问"
            session.stage_since = time.time()
            graph.update_state(_config(session_id), {"session": session.model_dump()})
            raise SessionConflictError(session.reason)
        _check_reply(session, action, expected_revision)
        graph.invoke(Command(resume={"action": action, **payload}), _config(session_id))
        session = get_session(session_id, refresh=False)

    # approved/pending 由 gate 挂起，真正的模型调用和查库放到锁外
    if session.stage in ("approved", "pending"):
        try:
            graph.invoke(Command(resume={"continue": True}), _config(session_id))
        except Exception as exc:  # noqa: BLE001 —— 锁外失败必须落 error
            _mark_error(session_id, exc)
            raise
    return get_session(session_id, refresh=False)
