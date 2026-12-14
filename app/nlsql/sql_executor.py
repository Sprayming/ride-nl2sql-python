"""查询执行层：先过 AST 白名单闸门，再走只读连接。

两层职责分得很清楚：
- `sql_guard` 只做判定，不碰数据库（纯函数，好测）
- `connection.execute_readonly_sql` 只负责执行，就算闸门被绕过也写不了库

`run_sql` 是两者的组合，也是单 Agent 与多 Agent 两条链路的共用入口。
"""

from __future__ import annotations

import re
import time
import uuid

from loguru import logger

from app.config import settings
from app.db.connection import execute_readonly_sql, execute_write_sql, restore_rows
from app.monitoring.metrics import record_sql_query
from app.nlsql.audit import audit_sql_write
from app.nlsql.sql_guard import GuardResult, guard_sql
from app.nlsql.write_snapshot import (
    SnapshotError,
    capture_before_image,
    load_snapshot,
    save_snapshot,
)


def _repair_llm_sql(sql: str) -> str | None:
    """LLM 常见残缺模式修复，返回修复后的 SQL（无法识别时返回 None）。

    当前能修的模式：
    - WITH 子句头被砍：`... GROUP BY x ) SELECT ... FROM <cte> ...`
      ↓ 补上 `WITH <cte> AS (... GROUP BY x)` 包裹内层。
    """
    # 孤立的 ) 紧接 SELECT，说明 CTE 的 WITH x AS ( 被截断了
    orphan = re.search(r"\)\s+SELECT\b", sql, re.IGNORECASE)
    if not orphan:
        return None

    before = sql[:orphan.start()].rstrip()
    after = sql[orphan.end():].lstrip()
    if before.endswith(")"):
        before = before[:-1].rstrip()

    if not before or not after:
        return None

    # 外层 SELECT 的 FROM 引用就是 CTE 名
    cte_match = re.search(r"\bFROM\s+(\w+)\b", after, re.IGNORECASE)
    if not cte_match:
        return None
    cte_name = cte_match.group(1)

    # 内层得是一条完整 SELECT
    if not re.search(r"^\s*SELECT\b", before, re.IGNORECASE):
        return None

    repaired = f"WITH {cte_name} AS (\n    {before}\n)\nSELECT {after}"
    return repaired


def check_sql(sql: str, *, allow_write: bool = False) -> GuardResult:
    """过闸门但不在数据库上执行，返回完整判定结果（原因码 + 规范化 SQL）。"""
    return guard_sql(sql, max_rows=settings.sql_max_rows, allow_write=allow_write)


def validate_sql(sql: str) -> bool:
    """兼容旧接口：只关心能不能执行。"""
    return check_sql(sql).ok


class SQLExecutionError(RuntimeError):
    """SQL 安全校验或数据库执行失败。"""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


def run_write_sql(sql: str, *, actor: str = "anonymous", confirm: bool = False) -> dict:
    """执行单条写入 SQL（INSERT / UPDATE / DELETE）。

    三道开关：全局 SQL_WRITE_ENABLED、接口 confirm=true、AST 闸门 allow_write。
    DDL 永远拒绝；影响行数超限整笔回滚；成功与失败都写审计日志。
    """
    if not settings.sql_write_enabled:
        raise SQLExecutionError("写入未开启：请设置 SQL_WRITE_ENABLED=true", "write_disabled")
    if not confirm:
        raise SQLExecutionError("写入需显式确认：confirm=true", "write_not_confirmed")

    result = check_sql(sql, allow_write=True)
    if not result.ok:
        message = f"SQL 被安全闸门拒绝 [{result.reason}]: {result.detail}"
        logger.warning(message)
        audit_sql_write(actor=actor, sql=sql, status="rejected", detail=result.reason)
        raise SQLExecutionError(message, result.reason)

    audit_id = uuid.uuid4().hex[:12]
    snapshot_path = ""
    statement = ""
    try:
        # UPDATE / DELETE 先取旧行；INSERT 没有旧行，返回 None
        snapshot = capture_before_image(
            result.sql,
            max_rows=settings.sql_write_max_affected_rows,
            timeout_seconds=settings.sql_timeout_seconds,
        )
        if snapshot:
            snapshot_path = save_snapshot(audit_id, snapshot)
            statement = snapshot["statement"]
    except SnapshotError as exc:
        logger.warning("写前快照失败: {}", exc)
        audit_sql_write(
            actor=actor, sql=result.sql, status="rejected",
            detail=exc.reason, audit_id=audit_id,
        )
        raise SQLExecutionError(str(exc), exc.reason) from exc

    try:
        affected = execute_write_sql(
            result.sql,
            max_affected_rows=settings.sql_write_max_affected_rows,
            timeout_seconds=settings.sql_timeout_seconds,
        )
    except Exception as e:  # noqa: BLE001 —— 统一转成业务错误并留审计
        logger.error("SQL write failed: {}", e)
        audit_sql_write(
            actor=actor, sql=result.sql, status="error",
            detail=str(e)[:200], audit_id=audit_id,
        )
        raise SQLExecutionError(f"SQL 写入失败: {e}", "execution_error") from e

    audit_sql_write(
        actor=actor, sql=result.sql, affected_rows=affected,
        audit_id=audit_id, statement=statement, snapshot_path=snapshot_path,
    )
    logger.info("SQL write committed: {} rows affected by {}", affected, actor)
    return {
        "sql": result.sql,
        "affected_rows": affected,
        "audit_id": audit_id,
        "rollback_available": bool(snapshot_path),
    }


def run_rollback_sql(audit_id: str, *, actor: str = "anonymous", confirm: bool = False) -> dict:
    """按 audit_id 把 UPDATE / DELETE 的旧值写回。"""
    if not settings.sql_write_enabled:
        raise SQLExecutionError("写入未开启：请设置 SQL_WRITE_ENABLED=true", "write_disabled")
    if not confirm:
        raise SQLExecutionError("回滚需显式确认：confirm=true", "write_not_confirmed")

    try:
        payload = load_snapshot(audit_id)
        restored = restore_rows(
            payload["table"],
            payload["columns"],
            payload["rows"],
            max_rows=settings.sql_write_max_affected_rows,
            timeout_seconds=settings.sql_timeout_seconds,
        )
    except SnapshotError as exc:
        audit_sql_write(
            actor=actor, sql=f"-- rollback {audit_id}", status="rollback_failed",
            detail=exc.reason, audit_id=audit_id,
        )
        raise SQLExecutionError(str(exc), exc.reason) from exc
    except Exception as exc:  # noqa: BLE001
        logger.error("Rollback failed: {}", exc)
        audit_sql_write(
            actor=actor, sql=f"-- rollback {audit_id}", status="rollback_failed",
            detail=str(exc)[:200], audit_id=audit_id,
        )
        raise SQLExecutionError(f"回滚失败: {exc}", "rollback_error") from exc

    audit_sql_write(
        actor=actor, sql=f"-- rollback {audit_id}", affected_rows=restored,
        status="rollback", audit_id=audit_id, table=payload["table"],
    )
    logger.info("Rollback {} restored {} rows", audit_id, restored)
    return {"audit_id": audit_id, "restored_rows": restored}


def run_sql(sql: str, *, strict: bool = False) -> tuple[list[dict], list[str]]:
    """校验并执行 LLM SQL；用户查询链路用 strict=True，避免失败被伪装成空结果。"""
    result = check_sql(sql)

    # parse_error 时对常见 LLM 残缺模式做一次自愈重试（WITH 头被砍等）
    if not result.ok and result.reason == "parse_error":
        repaired = _repair_llm_sql(sql)
        if repaired:
            repaired_result = check_sql(repaired)
            if repaired_result.ok:
                logger.warning(
                    "闸门对 LLM 残缺 SQL 自愈成功（parse_error → 修复为完整 SQL），"
                    "原 SQL 长度 {}，修复后长度 {}",
                    len(sql), len(repaired),
                )
                result = repaired_result
            else:
                logger.warning(
                    "LLM 残缺 SQL 自愈后闸门仍拒绝: {}",
                    repaired_result.detail[:120],
                )

    if not result.ok:
        message = f"SQL 被安全闸门拒绝 [{result.reason}]: {result.detail}"
        logger.warning(message)
        if strict:
            raise SQLExecutionError(message, result.reason)
        return [], []

    started = time.perf_counter()
    try:
        rows, columns = execute_readonly_sql(
            result.sql,
            max_rows=settings.sql_max_rows,
            timeout_seconds=settings.sql_timeout_seconds,
        )
        record_sql_query("success", time.perf_counter() - started)
        logger.info("SQL executed: {} rows returned", len(rows))
        return rows, columns
    except Exception as e:  # noqa: BLE001 —— 非严格模式保留底层工具的降级契约
        record_sql_query("error", time.perf_counter() - started)
        logger.error("SQL execution failed: {}", e)
        if strict:
            raise SQLExecutionError(f"SQL 执行失败: {e}", "execution_error") from e
        return [], []
