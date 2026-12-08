"""语义编译器的方言适配测试。

核心断言三件事：
1. MySQL / SQLite 的输出与改造前**逐字一致**（行为不变，守住回归）；
2. PostgreSQL / SQL Server 产出各自正确的方言语法（截断 / 行数限制 / 日期 cast）；
3. 参数化与方言无关——四种方言的 params 完全相同，占位符是 IR 层的事。
"""

import pytest

from app.nlsql.semantic.catalog import CATALOG
from app.nlsql.semantic.compiler import compile_plan
from app.nlsql.semantic.dialects import (
    MySQLProfile,
    PostgreSQLProfile,
    SQLServerProfile,
    SQLiteProfile,
    get_profile,
)
from app.nlsql.semantic.types import Plan


def _day_plan() -> Plan:
    return Plan(
        metric="gmv",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["day"],
        end_inclusive=True,
    )


def _time_col() -> str:
    return CATALOG.metrics["gmv"]["timeColumn"]  # "a.dt"


# ---------------- 回归：MySQL / SQLite 输出一字不差 ----------------


def test_mysql_legacy_output_unchanged():
    """默认 profile（mysql）的关键片段必须与历史版本逐字一致。"""
    sql = compile_plan(_day_plan())
    tc = _time_col()
    assert f"SUBSTR({tc}, 1, 10) AS dim1" in sql.text
    assert f"{tc} >= ? AND {tc} < ?" in sql.text
    assert sql.text.endswith("LIMIT 1001")
    assert not sql.text.startswith("SELECT TOP")
    # 参数化与方言无关
    assert sql.params == ["2026-09-01", "2026-10-01"]


def test_sqlite_equals_mysql():
    """SQLite 走公共子集，产出应与 MySQL 完全相同。"""
    mysql = compile_plan(_day_plan(), dialect=MySQLProfile())
    sqlite = compile_plan(_day_plan(), dialect=SQLiteProfile())
    assert mysql.text == sqlite.text
    assert mysql.params == sqlite.params


# ---------------- 新方言：PostgreSQL ----------------


def test_postgres_uses_to_char_and_date_cast():
    sql = compile_plan(_day_plan(), dialect=PostgreSQLProfile())
    tc = _time_col()
    assert f"TO_CHAR({tc}, 'YYYY-MM-DD') AS dim1" in sql.text
    # PG 必须显式 cast 参数为 date，否则 text 与 date 比较直接报错
    assert f"{tc} >= ?::date" in sql.text
    assert f"{tc} < ?::date" in sql.text
    # PG 仍用尾置 LIMIT
    assert sql.text.endswith("LIMIT 1001")
    assert not sql.text.startswith("SELECT TOP")
    # 参数化不变
    assert sql.params == ["2026-09-01", "2026-10-01"]


def test_postgres_month_truncation():
    plan = Plan(
        metric="gmv", start="2026-09-01", end="2026-09-30",
        dimensions=["month"], end_inclusive=True,
    )
    sql = compile_plan(plan, dialect="postgres")
    tc = _time_col()
    assert f"TO_CHAR({tc}, 'YYYY-MM') AS dim1" in sql.text


# ---------------- 新方言：SQL Server ----------------


def test_mssql_uses_top_prefix_and_convert():
    sql = compile_plan(_day_plan(), dialect=SQLServerProfile())
    tc = _time_col()
    # TOP 必须前置到 SELECT 后，不能用尾置 LIMIT
    assert sql.text.startswith("SELECT TOP 1001 ")
    assert "CONVERT(varchar(10), " in sql.text
    assert f"{tc}, 120) AS dim1" in sql.text
    assert " LIMIT " not in sql.text
    # 参数化不变
    assert sql.params == ["2026-09-01", "2026-10-01"]


def test_mssql_month_truncation():
    plan = Plan(
        metric="gmv", start="2026-09-01", end="2026-09-30",
        dimensions=["month"], end_inclusive=True,
    )
    sql = compile_plan(plan, dialect="mssql")
    tc = _time_col()
    assert f"LEFT(CONVERT(varchar(7), {tc}, 120), 7) AS dim1" in sql.text


# ---------------- 参数化与方言解耦 ----------------


def test_all_dialects_share_same_params():
    """四方言的 params 必须完全一致——占位符是 IR，不属于方言。"""
    expected = ["2026-09-01", "2026-10-01"]
    for name in ("mysql", "sqlite", "postgres", "mssql"):
        sql = compile_plan(_day_plan(), dialect=name)
        assert sql.params == expected, name


# ---------------- 工厂与 fail-closed ----------------


def test_get_profile_aliases():
    assert get_profile("mysql").name == "mysql"
    assert get_profile("pg").name == "postgres"
    assert get_profile("postgresql").name == "postgres"
    assert get_profile("sqlserver").name == "mssql"
    assert get_profile("sql_server").name == "mssql"


def test_unknown_dialect_fails_closed():
    """不支持的方言必须抛错，不能静默回退——避免下发不兼容 SQL。"""
    with pytest.raises(ValueError, match="不支持的数据库方言"):
        compile_plan(_day_plan(), dialect="oracle")


def test_dialect_string_overrides_settings():
    """传 dialect 字符串参数可覆盖 settings.db_driver。"""
    sql = compile_plan(_day_plan(), dialect="postgres")
    assert "?::date" in sql.text
