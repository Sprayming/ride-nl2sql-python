from __future__ import annotations
import os
import re
import sqlite3
import time
from pathlib import Path
from typing import Sequence

from loguru import logger

from app.config import settings

LOCAL_DB_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "ride_hailing.db"
PLATFORM_DB_PATH = LOCAL_DB_PATH.parent.parent.parent / "ride-data-platform" / "data" / "ride_platform.db"
# 优先连数据中台的真实库（只读）；没有时回退到本地示例库；两者都可用 NL2SQL_DB_PATH 覆盖
DB_PATH = Path(os.getenv("NL2SQL_DB_PATH") or (PLATFORM_DB_PATH if PLATFORM_DB_PATH.exists() else LOCAL_DB_PATH))
IS_PLATFORM_DB = DB_PATH.resolve() == PLATFORM_DB_PATH.resolve()
SQL_PATH = Path(__file__).resolve().parent.parent.parent / "data" / "schema_sqlite.sql"

# 查询硬上限：超过这个时间无论 SQL 写成什么样都中断
DEFAULT_QUERY_TIMEOUT_SECONDS = 5.0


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

    超时用 sqlite 的 progress handler 实现：每 1000 条虚拟机指令回调一次，
    返回非 0 即中断本次查询（长笛卡尔积、无索引全扫都会被打断）。
    """
    if is_mysql():
        import pymysql

        conn = get_warehouse_connection(timeout_seconds)
        try:
            with conn.cursor(pymysql.cursors.DictCursor) as cursor:
                cursor.execute(sql)
                columns = [desc[0] for desc in cursor.description] if cursor.description else []
                return [dict(row) for row in cursor.fetchmany(max_rows)], columns
        finally:
            conn.close()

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


def is_mysql() -> bool:
    """数仓是否走 MySQL（由 .env 的 DB_DRIVER 决定）。"""
    return settings.db_driver.strip().lower() == "mysql"


def get_warehouse_connection(timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS):
    """数仓只读连接：MySQL 用只读账号，SQLite 回退本地只读文件。

    MySQL 侧再加两道限制：会话默认只读事务 + MAX_EXECUTION_TIME，
    即使编译产物出问题也写不进数仓、也不会拖死连接池。
    """
    if not is_mysql():
        return get_readonly_connection(timeout_seconds)

    import pymysql

    timeout = max(1, int(timeout_seconds))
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
            cursor.execute(f"SET SESSION MAX_EXECUTION_TIME = {max(1, int(timeout_seconds * 1000))}")
    except Exception as exc:  # noqa: BLE001 —— 只读账号本身已保证权限，设置失败不阻断查询
        logger.warning("MySQL 只读会话设置失败（不影响只读账号）: {}", exc)
    return conn


def get_write_connection(timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS):
    """可写连接：MySQL 用 DML 专用账号；SQLite 只允许写本地示例库，不碰中台快照。"""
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
    """返回表的主键列；没有主键时返回空列表。"""
    if not re.fullmatch(r"\w+", table):
        return []
    if is_mysql():
        rows, _ = execute_warehouse_sql(
            f"SHOW KEYS FROM `{table}` WHERE Key_name = 'PRIMARY'", max_rows=50
        )
        return [str(row[4]) for row in rows]
    path = DB_PATH
    if not path.is_file():
        return []
    conn = sqlite3.connect(f"file:{path}?mode=ro&immutable=1", uri=True)
    try:
        rows = conn.execute(f"PRAGMA table_info(`{table}`)").fetchall()
        return [row[1] for row in rows if row[5]]
    finally:
        conn.close()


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


def _to_pymysql_placeholders(sql: str) -> str:
    """把编译器产出的 `?` 占位符换成 pymysql 的 `%s`（跳过引号内文本）。"""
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


def execute_warehouse_sql(
    sql: str,
    params: Sequence = (),
    *,
    max_rows: int = 1000,
    timeout_seconds: float = DEFAULT_QUERY_TIMEOUT_SECONDS,
    db_path: Path | None = None,
) -> tuple[list[list], list[str]]:
    """在数仓只读连接上执行参数化查询，统一 MySQL / SQLite 两种方言。

    返回 list[list] 与列名，方便语义层直接比较与渲染。
    多取一行用于判断是否超限，由调用方决定是否报错。
    """
    if db_path is not None or not is_mysql():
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

    conn = get_warehouse_connection(timeout_seconds)
    try:
        cursor = conn.cursor()
        if params:
            cursor.execute(_to_pymysql_placeholders(sql), tuple(params))
        else:
            cursor.execute(sql)
        columns = [desc[0] for desc in cursor.description] if cursor.description else []
        return [list(row) for row in cursor.fetchmany(max_rows + 1)], columns
    finally:
        conn.close()



def init_db():
    if is_mysql():
        logger.info("数仓使用 MySQL {}/{}，跳过本地 SQLite 初始化", settings.db_host, settings.db_name)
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
