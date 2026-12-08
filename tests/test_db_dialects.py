"""执行层方言适配测试（connection.py）。

覆盖四类断言：
1. 方言归一化 / sqlglot 映射 / 未知方言 fail-closed；
2. 占位符转换（sqlite 保持 ?，mysql/pg/mssql 转 %s，引号内不被误转）；
3. 四方言建连参数 + 只读护栏 SQL（用 mock 覆盖 connect→cursor→execute 真实链路，
   而不是用"连不上"冒充异常覆盖——经验 1951556）；
4. MySQL / SQLite 行为与改造前逐字不变，写路径对 pg/mssql fail-closed。
"""

import sys
import sqlite3
from unittest.mock import MagicMock

import pytest

from app.config import settings
from app.db import connection as conn_mod


@pytest.fixture(autouse=True)
def _isolate_dialect_state():
    """每个用例前后清空驱动缓存，并恢复 settings.db_driver。

    防止某用例直接赋值 db_driver 后泄漏到后续用例（其他文件默认 mysql）。
    """
    conn_mod._reset_driver_cache()
    original_driver = settings.db_driver
    yield
    settings.db_driver = original_driver
    conn_mod._reset_driver_cache()


@pytest.fixture
def fake_driver(monkeypatch):
    """安装一个 mock 驱动到 sys.modules 并返回 (driver, conn, cursor)。

    用法：driver, conn, cur = fake_driver("postgres")
    之后 _driver("postgres") 会返回该 mock（缓存已重置）。
    """
    def _install(dialect: str):
        mod_name = {"mysql": "pymysql", "postgres": "psycopg2", "mssql": "pymssql"}[dialect]
        driver = MagicMock(name=mod_name)
        conn = MagicMock(name="conn")
        cur = MagicMock(name="cursor")
        # 代码用 `with conn.cursor() as cursor:`，必须让 __enter__ 返回 cur 自身，
        # 否则 execute/description/fetchmany 会记录在自动生成的子 mock 上。
        cur.__enter__.return_value = cur
        cur.__exit__.return_value = False
        conn.cursor.return_value = cur
        cur.description = [("id",), ("cnt",)]
        cur.fetchmany.return_value = [(1, 10), (2, 20)]
        driver.connect.return_value = conn
        monkeypatch.setitem(sys.modules, mod_name, driver)
        conn_mod._reset_driver_cache()
        return driver, conn, cur

    return _install


def _executed_sqls(cur) -> list[str]:
    return [ca.args[0] for ca in cur.execute.call_args_list]


# ---------------- 方言归一化 / 映射 / fail-closed ----------------


def test_db_dialect_aliases_normalize(monkeypatch):
    for raw, expect in [
        ("mysql", "mysql"), ("MySQL", "mysql"),
        ("sqlite", "sqlite"), ("SQLite", "sqlite"),
        ("postgres", "postgres"), ("postgresql", "postgres"), ("pg", "postgres"),
        ("mssql", "mssql"), ("sqlserver", "mssql"), ("sql_server", "mssql"),
    ]:
        monkeypatch.setattr(settings, "db_driver", raw)
        assert conn_mod.db_dialect() == expect, raw


def test_sqlglot_dialect_map(monkeypatch):
    for raw, expect in [
        ("mysql", "mysql"), ("sqlite", "sqlite"),
        ("postgres", "postgres"), ("mssql", "tsql"),
    ]:
        monkeypatch.setattr(settings, "db_driver", raw)
        assert conn_mod.sqlglot_dialect() == expect, raw


def test_unknown_dialect_fails_closed(monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "oracle")
    with pytest.raises(ValueError, match="不支持的数据库方言"):
        conn_mod.db_dialect()
    with pytest.raises(ValueError, match="不支持的数据库方言"):
        conn_mod.get_warehouse_connection()


def test_is_mysql_semantics_preserved(monkeypatch):
    """is_mysql 只对 mysql 返回 True，其余（含 pg/mssql）False——24 处调用语义不变。"""
    monkeypatch.setattr(settings, "db_driver", "mysql")
    assert conn_mod.is_mysql() is True
    for raw in ("sqlite", "postgres", "pg", "mssql", "sqlserver"):
        monkeypatch.setattr(settings, "db_driver", raw)
        assert conn_mod.is_mysql() is False, raw


# ---------------- 占位符转换 ----------------


def test_convert_placeholders_sqlite_keeps_qmark():
    sql = "SELECT * FROM t WHERE a = ? AND b = ?"
    assert conn_mod._convert_placeholders(sql, "sqlite") == sql


def test_convert_placeholders_server_dialects_to_pyformat():
    sql = "SELECT * FROM t WHERE a = ? AND b = ?"
    expect = "SELECT * FROM t WHERE a = %s AND b = %s"
    for d in ("mysql", "postgres", "mssql"):
        assert conn_mod._convert_placeholders(sql, d) == expect, d


def test_convert_placeholders_skips_quoted_text():
    sql = "SELECT * FROM t WHERE name = '?' AND id = ? AND note = \"a?b\""
    for d in ("mysql", "postgres", "mssql"):
        out = conn_mod._convert_placeholders(sql, d)
        # 引号内的 ? 保持不动，只有 id = ? 被替换
        assert out == 'SELECT * FROM t WHERE name = \'?\' AND id = %s AND note = "a?b"', (d, out)


def test_to_pymysql_placeholders_backward_compat():
    sql = "a = ?"
    assert conn_mod._to_pymysql_placeholders(sql) == conn_mod._convert_placeholders(sql, "mysql")


# ---------------- 建连参数 + 只读护栏 ----------------


def test_mysql_connect_guards_unchanged(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "mysql")
    driver, conn, cur = fake_driver("mysql")
    got = conn_mod.get_warehouse_connection(timeout_seconds=5.0)
    assert got is conn
    kw = driver.connect.call_args.kwargs
    assert kw["host"] == settings.db_host
    assert kw["port"] == settings.db_port
    assert kw["database"] == settings.db_name
    assert kw["user"] == settings.db_user
    assert kw["password"] == settings.db_password
    assert kw["charset"] == "utf8mb4"
    assert kw["autocommit"] is True
    assert kw["connect_timeout"] == 5
    assert kw["read_timeout"] == 5
    executed = _executed_sqls(cur)
    assert "SET SESSION TRANSACTION READ ONLY" in executed
    assert any("MAX_EXECUTION_TIME" in s for s in executed)


def test_postgres_connect_guards(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "postgres")
    driver, conn, cur = fake_driver("postgres")
    got = conn_mod.get_warehouse_connection(timeout_seconds=3.0)
    assert got is conn
    kw = driver.connect.call_args.kwargs
    assert kw["host"] == settings.db_host
    assert kw["port"] == settings.db_port
    assert kw["dbname"] == settings.db_name  # psycopg2 用 dbname 不是 database
    assert kw["user"] == settings.db_user
    assert kw["password"] == settings.db_password
    assert kw["connect_timeout"] == 3
    conn.set_session.assert_called_once_with(readonly=True)
    assert any("statement_timeout" in s for s in _executed_sqls(cur))


def test_mssql_connect_guards(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "mssql")
    driver, conn, cur = fake_driver("mssql")
    got = conn_mod.get_warehouse_connection(timeout_seconds=4.0)
    assert got is conn
    kw = driver.connect.call_args.kwargs
    assert kw["server"] == settings.db_host  # pymssql 用 server 不是 host
    assert kw["port"] == settings.db_port
    assert kw["database"] == settings.db_name
    assert kw["user"] == settings.db_user
    assert kw["password"] == settings.db_password
    assert kw["login_timeout"] == 4
    assert kw["charset"] == "utf8"
    conn.autocommit.assert_called_once_with(True)
    assert any("LOCK_TIMEOUT" in s for s in _executed_sqls(cur))


# ---------------- execute_warehouse_sql 参数化执行 ----------------


def test_execute_warehouse_sql_postgres_converts_placeholders(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "postgres")
    driver, conn, cur = fake_driver("postgres")
    sql = "SELECT * FROM t WHERE a = ? AND b = ?"
    rows, cols = conn_mod.execute_warehouse_sql(sql, ["x", "y"], max_rows=5, timeout_seconds=2)
    called_sql, called_params = cur.execute.call_args.args
    assert called_sql == "SELECT * FROM t WHERE a = %s AND b = %s"
    assert called_params == ("x", "y")  # tuple，不是 list
    assert cols == ["id", "cnt"]
    assert rows == [[1, 10], [2, 20]]  # list[list]
    cur.fetchmany.assert_called_once_with(6)  # max_rows + 1


def test_execute_warehouse_sql_no_params_passes_raw(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "postgres")
    driver, conn, cur = fake_driver("postgres")
    sql = "SELECT 1"
    conn_mod.execute_warehouse_sql(sql, max_rows=5)
    # 无参数时不做占位符转换，原样下发
    assert cur.execute.call_args.args == (sql,)


def test_execute_warehouse_sql_preserves_quoted_placeholder(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "mssql")
    driver, conn, cur = fake_driver("mssql")
    sql = "SELECT * FROM t WHERE name = '?' AND id = ?"
    conn_mod.execute_warehouse_sql(sql, [5], max_rows=5)
    called_sql = cur.execute.call_args.args[0]
    assert called_sql == "SELECT * FROM t WHERE name = '?' AND id = %s"


def test_execute_warehouse_sql_sqlite_keeps_qmark_real(tmp_path, monkeypatch):
    """sqlite 分支用真实文件验证：? 不被转换，返回 list[list]。"""
    db = tmp_path / "t.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t (id INTEGER, name TEXT)")
    c.executemany("INSERT INTO t VALUES (?, ?)", [(1, "a"), (2, "b")])
    c.commit()
    c.close()
    monkeypatch.setattr(settings, "db_driver", "sqlite")
    monkeypatch.setattr(conn_mod, "DB_PATH", db)
    rows, cols = conn_mod.execute_warehouse_sql(
        "SELECT id, name FROM t WHERE id > ?", [1], max_rows=10
    )
    assert cols == ["id", "name"]
    assert rows == [[2, "b"]]


def test_db_path_override_forces_sqlite_even_when_postgres(tmp_path, monkeypatch):
    """显式 db_path 时永远走本地 sqlite 文件，即使 db_driver=postgres 也不触发 psycopg2。"""
    monkeypatch.setattr(settings, "db_driver", "postgres")
    # 若错误地走了 postgres 分支，connect 会被调用并立即失败（而非挂 5s 超时）
    bad = MagicMock()
    bad.connect.side_effect = AssertionError("不应触发 psycopg2 建连")
    monkeypatch.setitem(sys.modules, "psycopg2", bad)
    conn_mod._reset_driver_cache()

    db = tmp_path / "o.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE t (v INTEGER)")
    c.execute("INSERT INTO t VALUES (42)")
    c.commit()
    c.close()
    rows, cols = conn_mod.execute_warehouse_sql("SELECT v FROM t", db_path=db, max_rows=5)
    assert cols == ["v"]
    assert rows == [[42]]


# ---------------- execute_readonly_sql 返回 dict ----------------


def test_execute_readonly_sql_postgres_builds_dicts(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "postgres")
    driver, conn, cur = fake_driver("postgres")
    cur.description = [("id",), ("name",)]
    cur.fetchmany.return_value = [(1, "a"), (2, "b")]
    rows, cols = conn_mod.execute_readonly_sql("SELECT 1", max_rows=10, timeout_seconds=2)
    assert cols == ["id", "name"]
    assert rows == [{"id": 1, "name": "a"}, {"id": 2, "name": "b"}]
    # pg/mssql 无 DictCursor，cursor() 以无参方式调用
    assert conn.cursor.call_args.args == ()


def test_execute_readonly_sql_mysql_uses_dict_cursor(fake_driver, monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "mysql")
    driver, conn, cur = fake_driver("mysql")
    cur.fetchmany.return_value = [{"id": 1, "name": "a"}]
    rows, cols = conn_mod.execute_readonly_sql("SELECT 1", max_rows=10)
    assert rows == [{"id": 1, "name": "a"}]
    # 最后一次 cursor 调用必须带 DictCursor（行为与改造前一致）
    assert conn.cursor.call_args.args[0] is driver.cursors.DictCursor


# ---------------- 写路径 fail-closed ----------------


def test_write_path_fail_closed_for_postgres(monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "postgres")
    with pytest.raises(NotImplementedError):
        conn_mod.get_write_connection()
    with pytest.raises(NotImplementedError):
        conn_mod.primary_key_columns("orders")


def test_write_path_fail_closed_for_mssql(monkeypatch):
    monkeypatch.setattr(settings, "db_driver", "mssql")
    with pytest.raises(NotImplementedError):
        conn_mod.get_write_connection()


def test_primary_key_columns_sqlite_still_works(tmp_path, monkeypatch):
    """sqlite 主键检测行为不变（pg/mssql 才 fail-closed）。"""
    db = tmp_path / "pk.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE orders (id INTEGER PRIMARY KEY, name TEXT)")
    c.commit()
    c.close()
    monkeypatch.setattr(settings, "db_driver", "sqlite")
    monkeypatch.setattr(conn_mod, "DB_PATH", db)
    assert conn_mod.primary_key_columns("orders") == ["id"]
    assert conn_mod.primary_key_columns("no_such_table") == []
    assert conn_mod.primary_key_columns("bad;table") == []  # 非法表名短路


# ---------------- 驱动缓存幂等 / 可重置（经验 1951556） ----------------


def test_driver_cache_is_idempotent_and_resettable(monkeypatch):
    fake_a = MagicMock(name="fake_a")
    monkeypatch.setitem(sys.modules, "psycopg2", fake_a)
    conn_mod._reset_driver_cache()
    first = conn_mod._driver("postgres")
    second = conn_mod._driver("postgres")
    assert first is second is fake_a  # 多次调用返回同一对象（幂等）

    # 重置后可切换到另一个 mock，验证缓存确实被清空
    fake_b = MagicMock(name="fake_b")
    monkeypatch.setitem(sys.modules, "psycopg2", fake_b)
    conn_mod._reset_driver_cache()
    assert conn_mod._driver("postgres") is fake_b
