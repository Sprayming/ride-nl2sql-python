"""数据库方言适配层。

Compiler 产出的是「内部 IR SQL」：占位符统一用 ``?``（执行层
``_to_pymysql_placeholders`` 会按驱动转换），其余语法由 DialectProfile 决定。

为什么不把方言写死在 compiler 里：
- ``SUBSTR`` 在 SQL Server 不存在；
- ``LIMIT`` 在 SQL Server 要写成 ``TOP n`` 前置到 SELECT 后；
- 隐式 ``date`` 比较在 PostgreSQL 会失败，必须显式 cast；
- 这些差异在「模板骨架」层，不在「指标表达式」层。抽一个 profile 后，
  compiler 只调方法，新增一种数据库零改动编译流程。

方言识别不出来时 fail-closed（抛错），而不是静默回退到某个默认方言——
避免把不兼容的 SQL 下发到数据库触发难排查的语法/语义错误。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Optional

from app.config import settings


class DialectProfile(ABC):
    """编译器模板骨架的方言接口。"""

    name: str = "base"

    @abstractmethod
    def truncate_day(self, col: str) -> str:
        """把时间列截到「天」，用于按天分组。"""

    @abstractmethod
    def truncate_month(self, col: str) -> str:
        """把时间列截到「月」，用于按月分组。"""

    @abstractmethod
    def tail_limit(self, n: int) -> str:
        """尾置的行数限制片段（带前导空格）；不支持尾置 LIMIT 的方言返回空串。"""

    def top_prefix(self, n: int) -> str:
        """前置到 SELECT 后的行数限制片段（如 ``TOP n ``）；默认空串。"""
        return ""

    @abstractmethod
    def date_predicate(self, col: str, op: str) -> str:
        """时间列与参数的比较谓词，如 ``a.dt >= ?`` 或 ``a.dt >= ?::date``。"""

    def quote_ident(self, ident: str) -> str:
        """标识符引用。编译器默认不引用（依赖安全命名），需要时可调用。"""
        return ident


class MySQLProfile(DialectProfile):
    name = "mysql"

    def truncate_day(self, col: str) -> str:
        return f"SUBSTR({col}, 1, 10)"

    def truncate_month(self, col: str) -> str:
        return f"SUBSTR({col}, 1, 7)"

    def tail_limit(self, n: int) -> str:
        return f" LIMIT {n}"

    def date_predicate(self, col: str, op: str) -> str:
        # MySQL 会把字符串参数隐式转成日期/datetime，与 SUBSTR 截断口径一致
        return f"{col} {op} ?"

    def quote_ident(self, ident: str) -> str:
        return f"`{ident}`"


class SQLiteProfile(DialectProfile):
    """SQLite 与 MySQL 共享公共子集：SUBSTR / LIMIT / ? 都支持。

    保持与 MySQL 完全一致的输出，确保 sqlite 回退模式行为不变。
    """

    name = "sqlite"

    def truncate_day(self, col: str) -> str:
        return f"SUBSTR({col}, 1, 10)"

    def truncate_month(self, col: str) -> str:
        return f"SUBSTR({col}, 1, 7)"

    def tail_limit(self, n: int) -> str:
        return f" LIMIT {n}"

    def date_predicate(self, col: str, op: str) -> str:
        return f"{col} {op} ?"

    def quote_ident(self, ident: str) -> str:
        return f'"{ident}"'


class PostgreSQLProfile(DialectProfile):
    name = "postgres"

    def truncate_day(self, col: str) -> str:
        # 用 TO_CHAR 返回文本，与 MySQL SUBSTR 的返回形态（'yyyy-mm-dd'）一致
        return f"TO_CHAR({col}, 'YYYY-MM-DD')"

    def truncate_month(self, col: str) -> str:
        return f"TO_CHAR({col}, 'YYYY-MM')"

    def tail_limit(self, n: int) -> str:
        return f" LIMIT {n}"

    def date_predicate(self, col: str, op: str) -> str:
        # PG 不做 text -> date 隐式转换，必须显式 cast 参数，否则比较直接报错
        return f"{col} {op} ?::date"

    def quote_ident(self, ident: str) -> str:
        return f'"{ident}"'


class SQLServerProfile(DialectProfile):
    name = "mssql"

    def truncate_day(self, col: str) -> str:
        # CONVERT style 120 = yyyy-mm-dd hh:mi:ss；截前 10 位得到日期文本
        return f"CONVERT(varchar(10), {col}, 120)"

    def truncate_month(self, col: str) -> str:
        return f"LEFT(CONVERT(varchar(7), {col}, 120), 7)"

    def tail_limit(self, n: int) -> str:
        return ""

    def top_prefix(self, n: int) -> str:
        return f"TOP {n} "

    def date_predicate(self, col: str, op: str) -> str:
        return f"{col} {op} ?"

    def quote_ident(self, ident: str) -> str:
        return f"[{ident}]"


_PROFILES = {
    "mysql": MySQLProfile,
    "sqlite": SQLiteProfile,
    "postgres": PostgreSQLProfile,
    "postgresql": PostgreSQLProfile,
    "pg": PostgreSQLProfile,
    "mssql": SQLServerProfile,
    "sqlserver": SQLServerProfile,
    "sql_server": SQLServerProfile,
}


def get_profile(name: Optional[str] = None) -> DialectProfile:
    """按名称取方言；不传时读 settings.db_driver。不支持则 fail-closed。"""
    resolved = (name or settings.db_driver).strip().lower()
    cls = _PROFILES.get(resolved)
    if cls is None:
        supported = ", ".join(sorted(set(_PROFILES)))
        raise ValueError(f"不支持的数据库方言: {resolved!r}（可选: {supported}）")
    return cls()
