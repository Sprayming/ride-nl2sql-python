"""UPDATE / DELETE 的写前快照。

写入前把受影响行的旧值完整取出并落盘，回滚时按主键 REPLACE 回去。
只支持单表、带主键的 UPDATE / DELETE；多表更新、无主键表直接拒绝。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import sqlglot
from sqlglot import exp

from app.db.connection import execute_warehouse_sql, primary_key_columns, is_mysql

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_SNAPSHOT_DIR = BASE_DIR / "data" / "audit" / "snapshots"


class SnapshotError(RuntimeError):
    """快照无法生成（行数超限 / 无主键 / 多表写入等）。"""

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


def _snapshot_dir() -> Path:
    return Path(os.getenv("NL2SQL_SNAPSHOT_DIR") or DEFAULT_SNAPSHOT_DIR)


def describe_write(sql: str) -> dict:
    """解析写入 SQL，返回目标表、WHERE、是否为 INSERT。"""
    dialect = "mysql" if is_mysql() else "sqlite"
    node = sqlglot.parse_one(sql, read=dialect)

    if isinstance(node, exp.Insert):
        return {"statement": "insert", "table": "", "select": ""}

    if isinstance(node, exp.Update):
        name = "update"
        if node.args.get("from"):
            raise SnapshotError("不支持多表 UPDATE（无法安全快照）", "unsupported_write")
        extra = node.args.get("limit")
        order = node.args.get("order")
    elif isinstance(node, exp.Delete):
        name = "delete"
        if node.args.get("using"):
            raise SnapshotError("不支持多表 DELETE（无法安全快照）", "unsupported_write")
        extra = node.args.get("limit")
        order = node.args.get("order")
    else:
        raise SnapshotError(f"不支持的写入类型: {type(node).__name__}", "unsupported_write")

    table_node = node.this
    if not isinstance(table_node, exp.Table) or not table_node.name:
        raise SnapshotError("无法解析目标表", "unsupported_write")
    table = table_node.name

    parts = [f"SELECT * FROM {table}"]
    where = node.args.get("where")
    if where is not None:
        # sqlglot 的 Where / Order / Limit 节点自带关键字，直接拼即可
        parts.append(where.sql(dialect=dialect))
    if order is not None:
        parts.append(order.sql(dialect=dialect))
    if extra is not None:
        parts.append(extra.sql(dialect=dialect))
    return {"statement": name, "table": table, "select": " ".join(parts)}


def capture_before_image(
    sql: str, *, max_rows: int, timeout_seconds: float
) -> dict | None:
    """抓取 UPDATE / DELETE 的旧行；INSERT 不产生快照。"""
    info = describe_write(sql)
    if info["statement"] == "insert":
        return None

    table = info["table"]
    pk = primary_key_columns(table)
    if not pk:
        raise SnapshotError(f"表 {table} 没有主键，无法生成可回滚快照", "no_primary_key")

    rows, columns = execute_warehouse_sql(
        info["select"], max_rows=max_rows + 1, timeout_seconds=timeout_seconds
    )
    if len(rows) > max_rows:
        raise SnapshotError(
            f"受影响行数超过快照上限 {max_rows}，已拒绝写入", "too_many_rows"
        )
    return {
        "statement": info["statement"],
        "table": table,
        "columns": columns,
        "primary_key": pk,
        "rows": rows,
    }


def save_snapshot(audit_id: str, payload: dict) -> str:
    """把快照写成 JSON 文件，返回相对路径。"""
    path = _snapshot_dir() / f"{audit_id}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, default=str), encoding="utf-8"
    )
    return str(path)


def load_snapshot(audit_id: str) -> dict:
    """按 audit_id 读取快照。"""
    if not audit_id or any(c not in "0123456789abcdef" for c in audit_id.lower()):
        raise SnapshotError("audit_id 非法", "invalid_audit_id")
    path = _snapshot_dir() / f"{audit_id}.json"
    if not path.is_file():
        raise SnapshotError(f"找不到快照: {audit_id}", "snapshot_not_found")
    return json.loads(path.read_text(encoding="utf-8"))
