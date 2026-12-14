from __future__ import annotations
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Any, Sequence

from loguru import logger

from app.config import settings

LOCAL_DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "ride_hailing.db"
PLATFORM_DB_PATH = LOCAL_DB_PATH.parent.parent.parent / "ride-data-platform" / "data" / "ride_platform.db"
# 优先连数据中台的真实库（只读）；没有时回退到本地示例库；两者都可用 NL2SQL_DB_PATH 覆盖
DB_PATH = Path(os.getenv("NL2SQL_DB_PATH") or (PLATFORM_DB_PATH if PLATFORM_DB_PATH.exists() else LOCAL_DB_PATH))
# 容器/异地部署时快照可能挂在别的路径（如 compose 里的 /ride-data-platform/data），
# 按文件名兜底识别，避免把只读数仓快照当成可写演示库去做 schema 初始化。
IS_PLATFORM_DB = DB_PATH.resolve() == PLATFORM_DB_PATH.resolve() or DB_PATH.name == PLATFORM_DB_PATH.name
SQL_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "schema_sqlite.sql"

# 查询硬上限：超过这个时间无论 SQL 写成什么样都中断
DEFAULT_QUERY_TIMEOUT_SECONDS = 5.0

# 归一化 settings.db_driver 到标准方言名；与 semantic/dialects.py 的别名表保持一致。
# 执行层以这里为单一真相源；不支持的方言 fail-closed（抛 ValueError），不静默回退，
# 避免把不兼容的 SQL 下发到错误驱动触发难排查的语法/语义错误。
_DIALECT_ALIASES = {
    "mysql": "mysql",
    "sqlite": "sqlite",
    "postgres": "postgres",
    "postgresql": "postgres",
    "pg": "postgres",
    "mssql": "mssql",
    "sqlserver": "mssql",
    "sql_server": "mssql",
}

# 标准方言名 → sqlglot 解析用方言名（SQL Server 在 sqlglot 里叫 tsql，不叫 mssql）。
_SQLGLOT_DIALECTS = {
    "mysql": "mysql",
    "sqlite": "sqlite",
    "postgres": "postgres",
    "mssql": "tsql",
}

# 驱动模块懒加载缓存。Python 的 sys.modules 已幂等，这里再缓存一层是为了让测试能用
# monkeypatch 切换 mock 驱动（经验 1951556：驱动检测必须幂等且可重置）。
_DRIVER_CACHE: dict[str, Any] = {}


def db_dialect() -> str:
    """返回 settings.db_driver 的标准方言名（mysql / sqlite / postgres / mssql）。

    不支持的方言直接抛 ValueError——fail-closed，不静默回退到某个默认方言。
    """
    resolved = settings.db_driver.strip().lower()
    canonical = _DIALECT_ALIASES.get(resolved)
    if canonical is None:
        supported = ", ".join(sorted(set(_DIALECT_ALIASES)))
        raise ValueError(f"不支持的数据库方言: {resolved!r}（可选: {supported}）")
    return canonical


def sqlglot_dialect() -> str:
    """当前方言对应的 sqlglot 解析方言名（guard / 审批 / 写前快照解析 SQL 用）。"""
    return _SQLGLOT_DIALECTS[db_dialect()]


def _driver(dialect: str):
    """按标准方言名懒加载并缓存驱动模块。"""
    cached = _DRIVER_CACHE.get(dialect)
    if cached is not None:
        return cached
    if dialect == "mysql":
        import pymysql as driver
    elif dialect == "postgres":
        import psycopg2 as driver
    elif dialect == "mssql":
        import pymssql as driver
    else:
        raise ValueError(f"没有 {dialect!r} 对应的驱动")
    _DRIVER_CACHE[dialect] = driver
    return driver


def _reset_driver_cache() -> None:
    """测试用：清空驱动缓存，允许 monkeypatch 切换 mock 驱动。"""
    _DRIVER_CACHE.clear()


def _require_writable_dialect() -> None:
    """写入路径仅支持 mysql / sqlite；pg / mssql 暂未实现，fail-closed。

    不静默走错分支——否则 pg/mssql 上的 DML 会落到 sqlite 分支或发出方言错误的 SQL。
    """
    d = db_dialect()
    if d not in ("mysql", "sqlite"):
        raise NotImplementedError(
            f"写入路径暂不支持方言 {d!r}（仅 mysql / sqlite）；"
            f"如确需写入请先实现 {d} 的 DML 适配与快照回滚"
        )


def get_connection():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


def get_readonly_connection(timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS):
    """只读连接：库文件以 mode=ro 打开，再开 query_only。

    这是第二道兜底——即使 LLM 生成的 SQL 漏过了 AST 闸门，
    这一层在数据库层面也写不进去（ATTACH 的新库同样没有写权限）。
    """
    uri = f"file:{DB_PATH}?mode=ro&immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=timeout_seconds)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def execute_readonly_sql(
    sql: str,
    *,
    max_rows: int = 200,
    timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
) -> tuple[list[dict], list[str]]:
    """在只读连接上执行查询，带超时中断与结果行数上限。

    - sqlite：用 progress handler 实现超时（每 1000 条虚拟机指令回调一次，
      返回非 0 即中断本次查询，长笛卡尔积、无索引全扫都会被打断）；
    - mysql：用 DictCursor 直接返回 dict；
    - postgres / mssql：无等价 DictCursor，从 cursor.description 手动构建 dict。
    """
    d = db_dialect()
    if d == "sqlite":
        conn = get_readonly_connection(timeout_seconds)
        deadline = time.monotonic() + timeout_seconds
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)
        try:
            cursor = conn.execute(sql)
            columns = [desc[0] for desc in cursor.description] if cursor.description else []
            rows = [dict(row) for row in cursor.fetchmany(max_rows)]
            return rows, columns
        finally:
            conn.set_progress_handler(None, 0)
            conn.close()

    conn = get_warehouse_connection(timeout_seconds)
    try:
        if d == "mysql":
            pymysql = _driver("mysql")
            with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                cursor.execute(sql)
                columns = [desc[0] for desc in cursor.description] if cursor.description else []
                return [dict(row) for row in cursor.fetchmany(max_rows)], columns
        # postgres / mssql：无 DictCursor，从 description 手动构建 dict
        with conn.cursor() as cursor:
            cursor.execute(sql)
            columns = [desc[0] for desc in cursor.description] if cursor.description else []
            return [dict(zip(columns, row)) for row in cursor.fetchmany(max_rows)], columns
    finally:
        conn.close()


def is_mysql() -> bool:
    """数仓是否走 MySQL（由 .env 的 DB_DRIVER 决定）。"""
    return settings.db_driver.strip().lower() == "mysql"


def get_warehouse_connection(timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS):
    """数仓只读连接：按方言建连并加只读护栏。

    - mysql：只读账号 + 会话只读事务 + MAX_EXECUTION_TIME；
    - postgres：只读账号 + set_session(readonly=True) + statement_timeout；
    - mssql：只读账号 + LOCK_TIMEOUT（SQL Server 无会话级只读事务，
      只读靠账号权限兜底，应用层护栏弱于 mysql / pg）；
    - sqlite：回退本地只读文件（mode=ro + query_only）。
    不支持的方言在此 fail-closed（db_dialect 抛错），不会静默走错分支。
    """
    d = db_dialect()
    if d == "sqlite":
        return get_readonly_connection(timeout_seconds)

    timeout = max(1, int(timeout_seconds))
    ms = max(1, int(timeout_seconds * 1000))

    if d == "mysql":
        pymysql = _driver("mysql")
        conn = pymysql.connect(
            host=settings.db_host,
            port=settings.db_port,
            user=settings.db_user,
            password=settings.db_password,
            database=settings.db_name,
            charset="utf8mb4",
            autocommit=True,
            connect_timeout=timeout,
            read_timeout=timeout,
        )
        try:
            with conn.cursor() as cursor:
                cursor.execute("SET SESSION TRANSACTION READ ONLY")
                cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {ms}")
        except Exception as exc:  # noqa: BLE001 —— 只读账号本身已保证权限，设置失败不阻断查询
            logger.warning("MySQL 只读会话设置失败（不影响只读账号）: {}", exc)
        return conn

    if d == "postgres":
        psycopg2 = _driver("postgres")
        conn = psycopg2.connect(
            host=settings.db_host,
            port=settings.db_port,
            dbname=settings.db_name,
            user=settings.db_user,
            password=settings.db_password,
            connect_timeout=timeout,
        )
        try:
            conn.set_session(readonly=True)
            with conn.cursor() as cursor:
                cursor.execute(f"SET statement_timeout = '{ms}ms'")
        except Exception as exc:  # noqa: BLE001 —— 只读账号本身已保证权限
            logger.warning("PostgreSQL 只读会话设置失败（不影响只读账号）: {}", exc)
        return conn

    # mssql
    pymssql = _driver("mssql")
    conn = pymssql.connect(
        server=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        login_timeout=timeout,
        charset="utf8",
    )
    try:
        conn.autocommit(True)
        with conn.cursor() as cursor:
            cursor.execute(f"SET LOCK_TIMEOUT = {ms}")
    except Exception as exc:  # noqa: BLE001 —— 只读账号本身已保证权限
        logger.warning("SQL Server 会话设置失败: {}", exc)
    return conn


def get_write_connection(timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS):
    """可写连接：MySQL 用 DML 专用账号；SQLite 只允许写本地示例库，不碰中台快照。

    pg / mssql 的写入暂未实现，直接 fail-closed（NotImplementedError），
    不静默落到 sqlite 分支。
    """
    _require_writable_dialect()
    if is_mysql():
        import pymysql

        timeout = max(1, int(timeout_seconds))
        return pymysql.connect(
            host=settings.db_host,
            port=settings.db_port,
            user=settings.db_write_user,
            password=settings.db_write_password,
            database=settings.db_name,
            charset="utf8mb4",
            autocommit=False,
            connect_timeout=timeout,
            read_timeout=timeout,
        )

    if IS_PLATFORM_DB:
        raise RuntimeError("中台只读快照禁止写入，请配置独立的 SQLite 库或使用 MySQL 写入账号")
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=timeout_seconds)
    conn.row_factory = sqlite3.Row
    return conn


def execute_write_sql(
    sql: str,
    *,
    max_affected_rows: int = 1000,
    timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
) -> int:
    """执行单条 DML 并提交；影响行数超限或执行失败时整体回滚，返回影响行数。"""
    if is_mysql():
        import pymysql

        conn = get_write_connection(timeout_seconds)
        try:
            with conn.cursor() as cursor:
                cursor.execute(
                    f"SET SESSION MAX_EXECUTION_TIME = {max(1, int(timeout_seconds * 1000))}"
                )
                cursor.execute(sql)
                affected = max(cursor.rowcount, 0)
                if affected > max_affected_rows:
                    conn.rollback()
                    raise ValueError(
                        f"影响行数 {affected} 超过上限 {max_affected_rows}，已回滚"
                    )
                conn.commit()
                return affected
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    conn = get_write_connection(timeout_seconds)
    deadline = time.monotonic() + timeout_seconds
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)
    try:
        before = conn.total_changes
        conn.execute(sql)
        affected = conn.total_changes - before
        if affected > max_affected_rows:
            conn.rollback()
            raise ValueError(f"影响行数 {affected} 超过上限 {max_affected_rows}，已回滚")
        conn.commit()
        return affected
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.set_progress_handler(None, 0)
        conn.close()


def primary_key_columns(table: str) -> list[str]:
    """返回表的主键列；没有主键时返回空列表。

    mysql 用 SHOW KEYS，sqlite 用 PRAGMA table_info；pg / mssql 暂未实现，fail-closed。
    """
    if not re.fullmatch(r"\w+", table):
        return []
    d = db_dialect()
    if d == "mysql":
        rows, _ = execute_warehouse_sql(
            f"SHOW KEYS FROM `{table}` WHERE Key_name = 'PRIMARY'", max_rows=50
        )
        return [str(row[4]) for row in rows]
    if d == "sqlite":
        path = DB_PATH
        if not path.is_file():
            return []
        conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
        try:
            rows = conn.execute(f"PRAGMA table_info(`{table}`)").fetchall()
            return [row[1] for row in rows if row[5]]
        finally:
            conn.close()
    raise NotImplementedError(f"primary_key_columns 暂不支持方言 {d!r}")


def restore_rows(
    table: str,
    columns: list[str],
    rows: list[list],
    *,
    max_rows: int = 1000,
    timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
) -> int:
    """按主键 REPLACE 回写旧行，用于撤销 UPDATE / DELETE。"""
    if not re.fullmatch(r"\w+", table):
        raise ValueError(f"非法表名: {table}")
    if any(not re.fullmatch(r"\w+", c) for c in columns):
        raise ValueError("快照列名非法")
    if len(rows) > max_rows:
        raise ValueError(f"回滚行数 {len(rows)} 超过上限 {max_rows}")
    if not rows:
        return 0

    conn = get_write_connection(timeout_seconds)
    try:
        if is_mysql():
            col_sql = ",".join(f"`{c}`" for c in columns)
            placeholders = ",".join(["%s"] * len(columns))
            sql = f"REPLACE INTO `{table}` ({col_sql}) VALUES ({placeholders})"
        else:
            col_sql = ",".join(f'"{c}"' for c in columns)
            placeholders = ",".join(["?"] * len(columns))
            sql = f'INSERT OR REPLACE INTO "{table}" ({col_sql}) VALUES ({placeholders})'
        with conn.cursor() if is_mysql() else _null_context(conn) as cursor:
            target = cursor if is_mysql() else conn
            target.executemany(sql, [tuple(row) for row in rows])
        conn.commit()
        return len(rows)
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


class _null_context:
    """让 SQLite 与 pymysql 的游标写法共用同一段代码。"""

    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self.value

    def __exit__(self, *exc) -> bool:
        return False


def _convert_placeholders(sql: str, dialect: str) -> str:
    """把编译器 IR 的 ``?`` 占位符按驱动转换。

    - sqlite 保持 ``?``（qmark）；
    - mysql / postgres / mssql 都转成 ``%s``（pyformat，三家驱动一致）。
    跳过引号内文本，避免把字符串字面量里的 ``?`` 误替换。
    """
    if dialect == "sqlite":
        return sql
    result = []
    quote = ""
    for char in sql:
        if quote:
            result.append(char)
            if char == quote:
                quote = ""
        elif char in ("'", '"'):
            quote = char
            result.append(char)
        elif char == "?":
            result.append("%s")
        else:
            result.append(char)
    return "".join(result)


def _to_pymysql_placeholders(sql: str) -> str:
    """向后兼容：等价于 _convert_placeholders(sql, "mysql")。"""
    return _convert_placeholders(sql, "mysql")


def execute_warehouse_sql(
    sql: str,
    params: Sequence = (),
    *,
    max_rows: int = 1000,
    timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
    db_path: Path | None = None,
) -> tuple[list[list], list[str]]:
    """在数仓只读连接上执行参数化查询，统一 mysql / sqlite / postgres / mssql。

    返回 list[list] 与列名，方便语义层直接比较与渲染。
    多取一行用于判断是否超限，由调用方决定是否报错。
    db_path 显式指定时永远走本地 sqlite 文件（语义层快照等场景），与方言无关。
    """
    if db_path is not None or db_dialect() == "sqlite":
        path = Path(db_path) if db_path is not None else DB_PATH
        conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True, timeout=timeout_seconds)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only = ON")
        deadline = time.monotonic() + timeout_seconds
        conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 1000)
        try:
            cursor = conn.execute(sql, list(params))
            columns = [desc[0] for desc in cursor.description] if cursor.description else []
            return [list(row) for row in cursor.fetchmany(max_rows + 1)], columns
        finally:
            conn.set_progress_handler(None, 0)
            conn.close()

    d = db_dialect()
    conn = get_warehouse_connection(timeout_seconds)
    try:
        cursor = conn.cursor()
        if params:
            cursor.execute(_convert_placeholders(sql, d), tuple(params))
        else:
            cursor.execute(sql)
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        return [list(row) for row in cursor.fetchmany(max_rows + 1)], columns
    finally:
        conn.close()



def init_db():
    if db_dialect() != "sqlite":
        logger.info(
            "数仓使用 {} {}/{}，跳过本地 SQLite 初始化",
            db_dialect(), settings.db_host, settings.db_name,
        )
        return
    if IS_PLATFORM_DB:
        logger.info("使用数据中台只读库，跳过本地 schema 初始化: {}", DB_PATH)
        return
    conn = get_connection()
    schema = SQL_PATH.read_text(encoding="utf-8")
    conn.executescript(schema)
    conn.commit()
    conn.close()
    logger.info("SQLite DB initialized: {}", DB_PATH)


def execute_sql(sql: str) -> tuple[list[dict], list[str]]:
    conn = get_connection()
    try:
        cursor = conn.execute(sql)
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        rows = [dict(row) for row in cursor.fetchall()]
        return rows, columns
    except Exception as e:
        logger.error("SQL execute error: {}", e)
        return [], []
    finally:
        conn.close()
