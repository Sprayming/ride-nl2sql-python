from __future__ import annotations
import threading
import time
import uuid
from datetime import date, timedelta
from fastapi import APIRouter, HTTPException, Depends
from loguru import logger
from pydantic import Field
from typing import Optional

from app import llm_usage
from app.models import QueryRequest, SQLWriteRequest, SQLRollbackRequest
from app.db.connection import execute_warehouse_sql
from app.nlsql.sql_executor import (
    run_sql, run_write_sql, run_rollback_sql, SQLExecutionError,
)
from app.security.validators import sanitize_input, validate_question
from app.security.error_handlers import ValidationError, DatabaseError, LLMError
from app.auth.dependencies import get_current_user, get_current_user_optional, require_roles
from app.auth.models import ROLE_OPERATOR, ROLE_ANALYST

router = APIRouter(prefix="/api/query", tags=["Query"])


def _record_step(steps: list[dict], name: str, started: float, status: str = "ok",
                 error: str = "", tokens: int = 0) -> None:
    """记录单 Agent 链路的阶段耗时与 token（名称与评测中台节点 id 对齐）。"""
    steps.append({
        "name": name,
        "status": status,
        "duration_ms": round((time.perf_counter() - started) * 1000, 2),
        "tokens": int(tokens),
        "error": error,
    })


def _save_history(
    *, question: str, sql: str, rows: list, latency_ms: float, user: Optional[dict],
    summary: str = "", insight: str = "", recommendation: str = "",
    status: str = "success", error: str = "", tokens: int = 0,
) -> None:
    """执行成功后写入查询历史；写入失败只记日志，绝不影响取数结果返回。"""
    try:
        from app.history.database import create_query_history

        create_query_history(
            {
                "question": question,
                "sql": sql,
                "summary": summary,
                "insight": insight,
                "recommendation": recommendation,
                "data": (rows or [])[:100],
                "status": status,
                "error_message": error or None,
                "latency_ms": round(latency_ms, 2),
                "tokens_used": tokens,
            },
            user_id=(user or {}).get("id"),
        )
    except Exception as exc:  # noqa: BLE001 —— 历史只是旁路记录
        logger.warning("写入查询历史失败: {}", exc)


_DIMENSION_LABELS = {
    "none": "合计（不分组）",
    "day": "按天",
    "month": "按月",
    "city": "按城市",
    "after_sale_reason": "按售后原因",
    "buyer_level": "按买家分层",
    "category": "按品类",
    "freight_zone": "按运费区",
}


class DataRequest(QueryRequest):
    """取数请求。

    mode=plan：只解析口径并给出待确认 SQL（不查库，供确认卡展示）；
    mode=execute：才真正执行。plan_id 来自确认卡，保证执行的正是用户确认过的那条 SQL。
    """

    mode: str = Field(default="execute", pattern="^(plan|execute)$")
    plan_id: Optional[str] = Field(default=None, max_length=64)


class _PlanStore:
    """暂存待确认的取数计划（带 TTL 与容量上限）。

    计划在服务端冻结，确认时只认 plan_id，前端改不了要执行的 SQL。
    """

    def __init__(self, ttl: int = 600, limit: int = 200) -> None:
        self._ttl = ttl
        self._limit = limit
        self._items: dict[str, dict] = {}
        self._lock = threading.Lock()

    def put(self, payload: dict) -> str:
        token = uuid.uuid4().hex
        now = time.time()
        with self._lock:
            self._items = {key: item for key, item in self._items.items()
                           if now - item["created"] < self._ttl}
            while len(self._items) >= self._limit:
                self._items.pop(next(iter(self._items)))
            self._items[token] = {**payload, "created": now}
        return token

    def pop(self, token: str) -> Optional[dict]:
        with self._lock:
            item = self._items.pop(token, None)
        if not item or time.time() - item["created"] > self._ttl:
            return None
        return item


_plan_store = _PlanStore()

# planner 侧的技术性失败（模型未配置 / 输出不是合法 JSON）不等于「问题不支持」，
# 这类拒绝按系统故障上报（可重试），而不是当成业务拒绝。与
# app.nlsql.semantic.planner.PLANNER_UNAVAILABLE 保持一致。
_PLANNER_UNAVAILABLE = ("模型输出格式错误", "模型未配置")


def _plan_display(plan) -> dict:
    """把受控计划转成前端确认卡可直接展示的口径摘要。"""
    from app.nlsql.semantic.catalog import CATALOG

    metric = CATALOG.metric(plan.metric) or {}
    end = plan.end
    if end and plan.end_inclusive is False:  # 计划里是右开区间，展示时换成含末日
        try:
            end = (date.fromisoformat(end) - timedelta(days=1)).isoformat()
        except ValueError:
            pass
    dimensions = list(plan.dimensions or [])
    return {
        "metric": plan.metric,
        "metric_label": metric.get("name") or plan.metric,
        "dimensions": dimensions,
        "dimension_labels": [_DIMENSION_LABELS.get(item, item) for item in dimensions],
        "start": plan.start,
        "end": end,
        "city": plan.city,
        "cities": list(plan.cities or []),
        "category": plan.category,
        "freight_zone": plan.freight_zone,
    }


def _metric_options() -> list[dict]:
    """澄清卡可选的指标口径（键、名称、支持的分组维度）。"""
    from app.nlsql.semantic.catalog import CATALOG

    return [
        {
            "key": key,
            "name": item.get("name", key),
            "dimensions": list(item.get("dimensions") or []),
        }
        for key, item in (CATALOG.metrics or {}).items()
    ]


def _resolve_plan(question: str) -> dict:
    """把问题解析成可直接执行（或需确认）的计划，绝不执行。

    依次尝试：语义规则快路径 → LLM 规划 → Compiler 编译。
    只走受控链路，不再回退到「让模型自由写 SQL」。
    返回 status = plan / clarify / reject；planner 故障抛 LLMError。
    """
    from app.nlsql.semantic import compiler
    from app.nlsql.semantic.fastpath import diagnose, fast_plan

    plan = fast_plan(question)
    if plan is not None:
        try:
            sql = compiler.compile_plan(plan)
        except Exception as exc:  # noqa: BLE001 —— 快路径失败不影响后续链路
            logger.warning("快路径编译失败，改走语义规划: {}", exc)
        else:
            return {
                "status": "plan", "plan": plan, "sql": sql.text,
                "params": list(sql.params), "source": "fast",
                "explanation": "语义模型直出（未调用 LLM）", "reason": "",
            }

    # 规则先判口径缺口：缺指标 / 时间就直接出澄清卡（毫秒级，不用等模型）
    diagnosis = diagnose(question)
    if diagnosis["missing"]:
        partial = None
        if diagnosis["metric"]:
            from app.nlsql.semantic.types import Plan as SemanticPlan

            partial = SemanticPlan(
                metric=diagnosis["metric"],
                dimensions=diagnosis["dimensions"],
                end_inclusive=False,
            )
        return {
            "status": "clarify",
            "reason": diagnosis["reason"],
            "missing_fields": diagnosis["missing"],
            "plan": partial,
            "suggested": diagnosis["suggested"],
        }

    try:
        from app.nlsql.semantic.planner import safe_interpret
        from app.nlsql.semantic.types import Session as SemanticSession

        decision = safe_interpret(SemanticSession(id=uuid.uuid4().hex, messages=[question]))
    except Exception as exc:  # noqa: BLE001 —— planner 不可用时报错，不再回退自由写 SQL
        logger.error("语义规划不可用: {}", exc)
        raise LLMError("语义规划服务不可用，请稍后重试", "PLANNER_UNAVAILABLE") from exc

    if decision.status == "clarify":
        return {
            "status": "clarify",
            "reason": decision.reason or "这个问题还需要补充口径才能取数。",
            "missing_fields": list(decision.missing_fields or []),
            "plan": decision.plan,
        }

    if decision.status == "reject":
        reason = decision.reason or "这个问题暂不支持取数。"
        # 技术性拒绝（模型未配置 / 输出不合法）不是业务不支持，按故障上报
        if reason.startswith(_PLANNER_UNAVAILABLE):
            logger.error("语义规划失败: {}", reason)
            raise LLMError(f"语义规划失败，请稍后重试：{reason}", "PLANNER_UNAVAILABLE")
        return {"status": "reject", "reason": reason}

    if decision.plan is None:
        raise LLMError("语义规划未返回可执行计划，请稍后重试", "PLANNER_NO_PLAN")

    # 只走受控链路：compiler 模板化编译，不再让模型直接写 SQL
    sql = compiler.compile_plan(decision.plan)
    return {
        "status": "plan", "plan": decision.plan, "sql": sql.text,
        "params": list(sql.params), "source": "semantic",
        "explanation": "Planner 确定口径 → Compiler 模板化编译（参数化执行）",
        "reason": decision.reason or "",
    }


def _confirm_payload(question: str, resolved: dict, steps: list[dict], started: float) -> dict:
    """确认卡：冻结计划并返回待执行 SQL（未查库）。"""
    display = _plan_display(resolved["plan"]) if resolved.get("plan") is not None else None
    plan_id = _plan_store.put({
        "question": question,
        "sql": resolved["sql"],
        "params": list(resolved.get("params") or []),
        "plan": display,
        "source": resolved.get("source", "fast"),
    })
    return {
        "question": question,
        "stage": "confirm",
        "plan_id": plan_id,
        "plan": display,
        "sql": resolved["sql"],
        "sql_source": resolved.get("source", "fast"),
        "explanation": resolved.get("explanation", ""),
        "data": [],
        "columns": [],
        "row_count": 0,
        "execution_mode": resolved.get("source", "fast"),
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "steps": steps,
    }


def _clarify_payload(question: str, resolved: dict, steps: list[dict], started: float) -> dict:
    """澄清卡：口径不明确时不猜，把缺的字段和可选口径交回前端。"""
    from app.nlsql.semantic.catalog import CATALOG
    from app.nlsql.semantic.fastpath import suggest_range

    plan = resolved.get("plan")
    suggested = resolved.get("suggested") or suggest_range(question)
    return {
        "question": question,
        "stage": "clarify",
        "reason": resolved.get("reason", ""),
        "missing_fields": list(resolved.get("missing_fields") or []),
        "options": _metric_options(),
        "plan": _plan_display(plan) if plan is not None else None,
        "suggested": suggested,
        "data_range": CATALOG.data_range or {},
        "data": [],
        "columns": [],
        "row_count": 0,
        "execution_mode": "plan",
        "latency_ms": round((time.perf_counter() - started) * 1000, 2),
        "steps": steps,
    }


def _run_plan(sql: str, params: list, steps: list[dict], step_start: float):
    """执行一条已确定的 SQL：参数化走绑定，兜底链路走 run_sql 的闸门。"""
    try:
        if params:
            rows_raw, columns = execute_warehouse_sql(sql, params, max_rows=1000)
            rows = [dict(zip(columns, row)) for row in rows_raw]
        else:
            rows, columns = run_sql(sql, strict=True)
    except Exception as e:  # noqa: BLE001 —— 统一转成业务错误
        _record_step(steps, "execute_sql", step_start, "error", str(e))
        logger.error("SQL执行失败: {}", e)
        raise DatabaseError("数据库查询失败，请稍后重试", "SQL_EXECUTION_FAILED") from e
    _record_step(steps, "execute_sql", step_start)
    return rows, columns


@router.post("/data")
async def fetch_data_only(request: DataRequest, current_user: dict = Depends(get_current_user)):
    """单 Agent 取数：先出计划（澄清卡 / 确认卡），确认后才真正查库。

    标准问法走语义规则快路径（毫秒级出确认卡），模糊问法先澄清口径，
    用户点了「确认执行」才执行 SQL，并可直接导出 CSV。
    """
    start = time.perf_counter()
    steps: list[dict] = []
    llm_usage.reset()

    question = sanitize_input(request.question)
    is_valid, error_msg = validate_question(question)
    if not is_valid:
        raise ValidationError(error_msg, "INVALID_QUESTION")

    # 确认后执行：只跑确认卡上冻结的那条 SQL
    if request.plan_id:
        stored = _plan_store.pop(request.plan_id)
        if not stored:
            raise HTTPException(status_code=409, detail="确认卡已失效，请重新取数")
        step_start = time.perf_counter()
        rows, columns = _run_plan(stored["sql"], stored.get("params") or [], steps, step_start)
        _save_history(
            question=question, sql=stored["sql"], rows=rows,
            latency_ms=(time.perf_counter() - start) * 1000, user=current_user,
        )
        return {
            "question": question,
            "stage": "done",
            "plan_id": request.plan_id,
            "plan": stored.get("plan"),
            "sql": stored["sql"],
            "explanation": "",
            "data": rows[:1000],
            "row_count": len(rows),
            "columns": columns,
            "execution_mode": stored.get("source", "fast"),
            "latency_ms": round((time.perf_counter() - start) * 1000, 2),
            "steps": steps,
        }

    step_start = time.perf_counter()
    resolved = _resolve_plan(question)
    status = resolved["status"]
    if status == "reject":
        reason = resolved.get("reason") or "这个问题暂不支持取数"
        # 规划步记 blocked 而非 error：不是执行失败，是口径不支持
        _record_step(steps, "plan", step_start, "blocked", reason)
        _save_history(
            question=question, sql="", rows=[], user=current_user,
            latency_ms=(time.perf_counter() - start) * 1000,
            status="rejected", error=reason,
        )
        raise ValidationError(reason, "PLAN_REJECTED")
    if status == "clarify":
        _record_step(steps, "plan", step_start, "blocked", "口径不明确")
        return _clarify_payload(question, resolved, steps, start)

    tokens = llm_usage.summary()
    _record_step(steps, "plan", step_start, "ok", "", tokens["total_tokens"])

    if request.mode == "plan":
        return _confirm_payload(question, resolved, steps, start)

    # 兼容旧调用（不带 plan_id 直接 execute）：解析完立即执行
    step_start = time.perf_counter()
    rows, columns = _run_plan(resolved["sql"], resolved.get("params") or [], steps, step_start)
    _save_history(
        question=question, sql=resolved["sql"], rows=rows,
        latency_ms=(time.perf_counter() - start) * 1000, user=current_user,
    )
    return {
        "question": question,
        "stage": "done",
        "plan": _plan_display(resolved["plan"]) if resolved.get("plan") is not None else None,
        "sql": resolved["sql"],
        "explanation": resolved.get("explanation", ""),
        "data": rows[:1000],
        "row_count": len(rows),
        "columns": columns,
        "execution_mode": resolved.get("source", "fast"),
        "latency_ms": round((time.perf_counter() - start) * 1000, 2),
        "steps": steps,
    }


@router.post("/write", dependencies=[Depends(require_roles(ROLE_OPERATOR))])
async def write_sql(request: SQLWriteRequest, user=Depends(get_current_user_optional)):
    """执行单条写入 SQL（INSERT / UPDATE / DELETE）。

    默认关闭：需要服务端 SQL_WRITE_ENABLED=true，且请求体显式 confirm=true。
    DDL 一律拒绝；影响行数超限整笔回滚；每次尝试写审计日志。
    """
    actor = "anonymous"
    if user:
        actor = str(user.get("username") or user.get("email") or user.get("id") or "anonymous")
    try:
        return run_write_sql(request.sql, actor=actor, confirm=request.confirm)
    except SQLExecutionError as exc:
        raise HTTPException(
            status_code=400,
            detail={"reason": exc.reason, "message": str(exc)},
        ) from exc


@router.post("/write/rollback", dependencies=[Depends(require_roles(ROLE_OPERATOR))])
async def rollback_sql(request: SQLRollbackRequest, user=Depends(get_current_user_optional)):
    """按 audit_id 把 UPDATE / DELETE 的旧值写回（需 confirm=true）。"""
    actor = "anonymous"
    if user:
        actor = str(user.get("username") or user.get("email") or user.get("id") or "anonymous")
    try:
        return run_rollback_sql(request.audit_id, actor=actor, confirm=request.confirm)
    except SQLExecutionError as exc:
        raise HTTPException(
            status_code=400,
            detail={"reason": exc.reason, "message": str(exc)},
        ) from exc


@router.post("/multi-agent", dependencies=[Depends(require_roles(ROLE_ANALYST))])
async def multi_agent_query(request: QueryRequest, user=Depends(get_current_user_optional)):
    """多Agent协作查询接口"""
    from app.agent.orchestrator import multi_agent_orchestrator

    start = time.perf_counter()

    try:
        # 输入验证
        question = sanitize_input(request.question)
        is_valid, error_msg = validate_question(question)
        if not is_valid:
            raise ValidationError(error_msg, "INVALID_QUESTION")

        actor = "anonymous"
        if user:
            actor = str(user.get("username") or user.get("email") or user.get("id") or "anonymous")

        # 口径缺口先用规则判掉：缺指标 / 时间时直接给澄清卡，不白跑一次模型
        if not request.confirm:
            from app.nlsql.semantic.fastpath import diagnose
            from app.nlsql.semantic.types import Plan as SemanticPlan

            diagnosis = diagnose(question)
            if diagnosis["missing"]:
                partial = None
                if diagnosis["metric"]:
                    partial = SemanticPlan(
                        metric=diagnosis["metric"],
                        dimensions=diagnosis["dimensions"],
                        end_inclusive=False,
                    )
                payload = _clarify_payload(
                    question,
                    {
                        "reason": diagnosis["reason"],
                        "missing_fields": diagnosis["missing"],
                        "plan": partial,
                        "suggested": diagnosis["suggested"],
                    },
                    [],
                    start,
                )
                payload["execution_mode"] = "multi-agent"
                return payload

        # 多Agent处理：confirm 为审批指纹时走「确认执行」分支
        result = await multi_agent_orchestrator.process(question, confirm=request.confirm, actor=actor)

        elapsed = (time.perf_counter() - start) * 1000

        # 审批中断：返回待确认信息，前端弹卡后凭指纹重试
        if result.get("stage") == "needs_approval":
            approval = result.get("result", {})
            return {
                "question": question,
                "execution_id": result.get("execution_id"),
                "stage": "needs_approval",
                "sql": approval.get("sql", ""),
                "fingerprint": approval.get("fingerprint", ""),
                "approval_reason": approval.get("approval_reason", ""),
                "approval_detail": approval.get("approval_detail", ""),
                "data": [],
                "latency_ms": round(elapsed, 2),
                "execution_mode": "multi-agent",
                "message": "该查询需要人工确认后执行",
            }

        # 口径不明确：返回澄清卡（选项 + 缺失字段），补充后重新提交问题
        if result.get("stage") == "clarify":
            from app.nlsql.semantic.types import Plan as SemanticPlan

            clarify = result.get("result", {})
            partial = None
            if clarify.get("plan"):
                try:
                    partial = SemanticPlan(**clarify["plan"])
                except Exception:  # noqa: BLE001 —— 计划结构异常时澄清卡不带预填
                    partial = None
            payload = _clarify_payload(
                question,
                {
                    "reason": clarify.get("reason", ""),
                    "missing_fields": clarify.get("missing_fields") or [],
                    "plan": partial,
                },
                result.get("steps", []),
                start,
            )
            payload["execution_id"] = result.get("execution_id")
            payload["execution_mode"] = "multi-agent"
            return payload

        # 业务不支持：明确告知口径不在范围内，不包装成「已完成」或系统故障
        if result.get("stage") == "rejected":
            rejected = result.get("result", {})
            reason = rejected.get("reason", "这个问题暂不支持取数")
            # 记录被拒的问法，便于后续补齐语义目录（status 与真故障区分）
            _save_history(
                question=question, sql="", rows=[], latency_ms=elapsed, user=user,
                status="rejected", error=reason,
            )
            return {
                "question": question,
                "execution_id": result.get("execution_id"),
                "stage": "rejected",
                "reason": reason,
                "sql": "",
                "data": [],
                "latency_ms": round(elapsed, 2),
                "execution_mode": "multi-agent",
                "steps": result.get("steps", []),
                "message": reason,
            }

        # 提取结果；完整分析与报告结构供独立工作台展示。
        agent_result = result.get("result", {})
        shared_context = result.get("shared_context", {})
        recommendation = "\n".join([
            f"- {r.get('action', '')}"
            for r in agent_result.get("recommendations", [])
        ])

        _save_history(
            question=question,
            sql=agent_result.get("sql", ""),
            rows=agent_result.get("data", []),
            summary=agent_result.get("summary", ""),
            insight=agent_result.get("analysis", ""),
            recommendation=recommendation,
            latency_ms=elapsed,
            user=user,
            status="success" if result.get("stage", "done") == "done" else "error",
            error=result.get("error") or "",
        )

        return {
            "question": question,
            "execution_id": result.get("execution_id"),
            "sql": agent_result.get("sql", ""),
            "summary": agent_result.get("summary", ""),
            "insight": agent_result.get("analysis", ""),
            "recommendation": recommendation,
            "data": agent_result.get("data", [])[:100],
            "latency_ms": round(elapsed, 2),
            "agent_trace": result.get("agent_trace", {}),
            "agents_used": result.get("agents_used", []),
            "analysis_result": shared_context.get("analysis_result", {}),
            "report_result": shared_context.get("report_result", {}),
            "steps": result.get("steps", []),
            "stage": result.get("stage", "done"),
            "error": result.get("error"),
            "execution_mode": "multi-agent"
        }

    except (ValidationError, DatabaseError, LLMError):
        raise
    except Exception as e:
        logger.error("多Agent查询失败: {}", e)
        raise HTTPException(status_code=500, detail="查询失败，请稍后重试")


@router.get("/agent-status")
async def get_agent_status():
    """获取Agent系统状态"""
    from app.agent.orchestrator import multi_agent_orchestrator
    
    try:
        status = multi_agent_orchestrator.get_system_status()
        return status
    except Exception as e:
        logger.error("获取Agent状态失败: {}", e)
        raise HTTPException(status_code=500, detail="获取状态失败")


@router.get("/execution/{execution_id}", dependencies=[Depends(require_roles(ROLE_ANALYST))])
async def get_execution(execution_id: str):
    """查询某次多 Agent 编排的执行 journal：每个步骤状态 + 可恢复点。

    进程崩溃后，凭 execution_id 重放事件即可知道「上次跑到哪、从哪恢复」。
    """
    from app.agent.journal import execution_journal

    report = execution_journal.recover(execution_id)
    if report["event_count"] == 0:
        raise HTTPException(status_code=404, detail="未找到该执行的 journal 记录")
    return report
