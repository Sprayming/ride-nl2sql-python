from __future__ import annotations
import time
from fastapi import APIRouter, HTTPException, Depends
from loguru import logger
from typing import Optional

from app import llm_usage
from app.models import QueryRequest, AnalysisResult, SQLWriteRequest, SQLRollbackRequest
from app.nlsql.sql_generator import generate_sql
from app.nlsql.sql_executor import (
    run_sql, run_write_sql, run_rollback_sql, SQLExecutionError,
)
from app.analysis.interpreter import interpret
from app.analysis.recommender import recommend
from app.security.validators import sanitize_input, validate_question
from app.security.error_handlers import ValidationError, DatabaseError, LLMError
from app.auth.dependencies import get_current_user_optional, require_roles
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


@router.post("/", response_model=AnalysisResult)
async def natural_language_query(request: QueryRequest):
    """自然语言查询接口（单Agent模式）"""
    start = time.perf_counter()
    steps: list[dict] = []
    llm_usage.reset()
    
    try:
        # 输入验证
        step_start = time.perf_counter()
        question = sanitize_input(request.question)
        is_valid, error_msg = validate_question(question)
        _record_step(steps, "validate_question", step_start, "ok" if is_valid else "error", "" if is_valid else error_msg)
        if not is_valid:
            raise ValidationError(error_msg, "INVALID_QUESTION")
        
        # 生成SQL
        step_start = time.perf_counter()
        tokens_before = llm_usage.summary()["total_tokens"]
        try:
            sql, explanation = generate_sql(question)
            _record_step(steps, "generate_sql", step_start, "ok" if sql else "error",
                         "" if sql else "无法生成SQL",
                         llm_usage.summary()["total_tokens"] - tokens_before)
        except Exception as e:
            _record_step(steps, "generate_sql", step_start, "error", str(e),
                         llm_usage.summary()["total_tokens"] - tokens_before)
            logger.error("SQL生成失败: {}", e)
            raise LLMError("SQL生成失败，请稍后重试", "SQL_GENERATION_FAILED")
        
        if not sql:
            raise ValidationError("无法生成有效的SQL查询", "NO_SQL_GENERATED")
        
        # 执行SQL
        step_start = time.perf_counter()
        try:
            rows, columns = run_sql(sql, strict=True)
            _record_step(steps, "execute_sql", step_start)
        except Exception as e:
            _record_step(steps, "execute_sql", step_start, "error", str(e))
            logger.error("SQL执行失败: {}", e)
            raise DatabaseError("数据库查询失败，请稍后重试", "SQL_EXECUTION_FAILED")
        
        # 数据分析
        step_start = time.perf_counter()
        tokens_before = llm_usage.summary()["total_tokens"]
        try:
            summary = interpret(question, sql, rows)
            _record_step(steps, "interpret", step_start,
                         tokens=llm_usage.summary()["total_tokens"] - tokens_before)
        except Exception as e:
            _record_step(steps, "interpret", step_start, "error", str(e),
                         llm_usage.summary()["total_tokens"] - tokens_before)
            logger.warning("数据分析失败: {}", e)
            summary = f"数据查询完成，共返回 {len(rows)} 条记录"
        
        # 生成建议
        step_start = time.perf_counter()
        tokens_before = llm_usage.summary()["total_tokens"]
        try:
            advice = recommend(question, rows)
            _record_step(steps, "recommend", step_start,
                         tokens=llm_usage.summary()["total_tokens"] - tokens_before)
        except Exception as e:
            _record_step(steps, "recommend", step_start, "error", str(e),
                         llm_usage.summary()["total_tokens"] - tokens_before)
            logger.warning("建议生成失败: {}", e)
            advice = "暂无具体建议"
        
        elapsed = (time.perf_counter() - start) * 1000
        usage = llm_usage.summary()
        
        return AnalysisResult(
            question=question,
            sql=sql,
            summary=summary,
            insight=explanation,
            recommendation=advice,
            data=rows[:100],
            latency_ms=round(elapsed, 2),
            tokens_used=usage["total_tokens"],
            prompt_tokens=usage["prompt_tokens"],
            completion_tokens=usage["completion_tokens"],
            steps=steps,
        )
    
    except (ValidationError, DatabaseError, LLMError) as exc:
        # 失败路径也要把已执行的节点带出去，评测中台才能定位卡在哪个节点。
        exc.steps = steps
        raise
    except Exception as e:
        logger.error("查询失败: {}", e)
        raise HTTPException(status_code=500, detail="查询失败，请稍后重试")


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

        # 提取结果；完整分析与报告结构供独立工作台展示。
        agent_result = result.get("result", {})
        shared_context = result.get("shared_context", {})

        return {
            "question": question,
            "execution_id": result.get("execution_id"),
            "sql": agent_result.get("sql", ""),
            "summary": agent_result.get("summary", ""),
            "insight": agent_result.get("analysis", ""),
            "recommendation": "\n".join([
                f"- {r.get('action', '')}"
                for r in agent_result.get("recommendations", [])
            ]),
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
