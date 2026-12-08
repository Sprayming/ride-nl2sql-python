"""写入审计：每次 DML 尝试（成功 / 被拒 / 出错）追加一行 JSONL，便于事后追溯。"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path

from loguru import logger

from app.monitoring.trace import get_trace_id

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_AUDIT_DIR = BASE_DIR / "data" / "audit"


def audit_sql_write(
    *,
    actor: str,
    sql: str,
    affected_rows: int = 0,
    status: str = "ok",
    detail: str = "",
    audit_id: str = "",
    statement: str = "",
    table: str = "",
    snapshot_path: str = "",
) -> None:
    """写入一行审计记录；审计文件不可写时只告警，不阻断业务。"""
    path = Path(os.getenv("NL2SQL_AUDIT_DIR") or DEFAULT_AUDIT_DIR) / "sql_writes.jsonl"
    record = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "trace_id": get_trace_id(),
        "actor": actor,
        "status": status,
        "affected_rows": affected_rows,
        "sql": sql,
        "detail": detail,
        "audit_id": audit_id,
        "statement": statement,
        "table": table,
        "snapshot_path": snapshot_path,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("写入审计日志失败: {}", exc)
