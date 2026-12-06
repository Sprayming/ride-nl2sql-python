"""语义层的只读执行器。

对照小哲电商的 ReadOnlyQueryExecutor.java：
- 只读连接（MySQL 只读账号 / SQLite mode=ro + query_only）；
- 参数化执行，不接受拼接 SQL；
- 超过 1000 行直接报错，让用户缩小范围，而不是悄悄截断。

数仓方言由 DB_DRIVER 决定：mysql 时直连 ride_platform 的 ADS 宽表，
sqlite 时回退本地库（测试与无 MySQL 环境仍可跑）。
"""

from __future__ import annotations

from pathlib import Path
from typing import List, Sequence

from app.config import settings
from app.db.connection import execute_warehouse_sql

MAX_RESULT_ROWS = 1000


class SemanticExecutionError(RuntimeError):
    """执行失败或结果超限。"""


def execute(
    sql_text: str,
    params: Sequence = (),
    *,
    db_path: Path | None = None,
    max_rows: int = MAX_RESULT_ROWS,
    timeout_seconds: float | None = None,
) -> tuple[List[List], List[str]]:
    """在数仓只读连接上执行参数化查询。

    超时与行数上限都由底层连接统一处理：MySQL 用 MAX_EXECUTION_TIME，
    SQLite 用 progress handler；这里只负责把超限翻译成明确的业务错误。
    """
    timeout = timeout_seconds or settings.sql_timeout_seconds
    try:
        rows, columns = execute_warehouse_sql(
            sql_text,
            params,
            max_rows=max_rows,
            timeout_seconds=timeout,
            db_path=db_path,
        )
    except Exception as exc:  # noqa: BLE001 —— 驱动异常统一收敛为语义层错误
        raise SemanticExecutionError(str(exc)) from exc

    if len(rows) > max_rows:
        raise SemanticExecutionError(f"结果超过 {max_rows} 行，请缩小范围或增加分组")
    return rows, columns
