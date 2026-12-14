from __future__ import annotations
import json
from pathlib import Path

from app.db.connection import IS_PLATFORM_DB, execute_sql, execute_warehouse_sql, is_mysql

ROOT = Path(__file__).resolve().parent.parent.parent


def _describe_columns(table: str) -> str:
    """按当前方言列出字段：MySQL 用 SHOW COLUMNS，SQLite 用 PRAGMA table_info。"""
    if is_mysql():
        rows, _ = execute_warehouse_sql(f"SHOW COLUMNS FROM {table}", max_rows=100)
        return ", ".join(f"{row[0]} {row[1]}" for row in rows)
    rows, _ = execute_warehouse_sql(f"PRAGMA table_info({table})", max_rows=100)
    # PRAGMA 返回 cid / name / type / notnull / dflt_value / pk
    return ", ".join(f"{row[1]} {row[2]}" for row in rows)


def _describe_warehouse() -> str:
    """自由 SQL 链路使用与受控语义层相同的真实 ADS 数仓。"""
    model_path = ROOT / "app" / "nlsql" / "semantic" / "resources" / "semantic-model.json"
    model = json.loads(model_path.read_text(encoding="utf-8"))
    date_range = model.get("dataRange") or {}
    lines = [f"数据日期范围：{date_range.get('start')} 至 {date_range.get('end')}（包含首尾日期）。"]
    for table, spec in (model.get("models") or {}).items():
        lines.append(f"\n表 {table}: {spec.get('description', '')}")
        try:
            lines.append("字段: " + _describe_columns(table))
        except Exception as exc:  # noqa: BLE001 —— 保留业务 Schema，执行阶段会明确上报连接错误
            lines.append(f"字段读取失败: {exc}")
    return "\n".join(lines)


def describe_tables() -> str:
    # MySQL 直连数据中台，或本地挂载的数据中台只读快照，都按真实 ADS 数仓描述；
    # 只有跑演示样本库时才会用到本地 schema.sql。
    if is_mysql() or IS_PLATFORM_DB:
        return _describe_warehouse()
    schema_path = ROOT / "data" / "schema.sql"
    if schema_path.exists():
        return schema_path.read_text(encoding="utf-8")
    return ""


def get_table_info() -> str:
    try:
        tables = ["drivers", "coupon_types", "coupons", "orders", "redemptions"]
        info_parts = []
        for table in tables:
            rows, cols = execute_sql(f"DESCRIBE {table}")
            info_parts.append(f"表名: {table}")
            for row in rows:
                info_parts.append(f"  {row['Field']} ({row['Type']})")
        return "\n".join(info_parts)
    except Exception as e:
        return f"无法获取表信息: {e}"
