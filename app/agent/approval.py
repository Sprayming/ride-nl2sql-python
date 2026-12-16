"""多 Agent 链路的审批闸 + 计划冻结。

两条链路（语义层 /api/nlsql 与多 Agent /api/query/multi-agent）都走「受控计划 →
Compiler 编译」。本模块在编译产物与 run_sql 之间加一道闸：

1. 生成 SQL 后计算 sha256 指纹
2. 判定风险：写操作直接拒绝；无 LIMIT / 多表 JOIN 需审批；其余放行
3. 需审批时把 SQL 与 params 一起冻结进短时缓存，返回「待确认」给前端
4. 用户带指纹确认时，取出冻结 SQL 重新核对指纹，一致才执行——保证展示给用户的
   与实际执行的是同一份，防止等待期间被篡改
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import sqlglot
from sqlglot import exp
from loguru import logger

from app.cache.redis_cache import MemoryCache
from app.monitoring.trace import get_trace_id

_WRITE_ROOTS = (exp.Insert, exp.Update, exp.Delete)
_READ_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)


def sql_fingerprint(sql: str) -> str:
    """SQL 的冻结指纹：对空白规范化后的文本取 sha256。"""
    normalized = " ".join((sql or "").split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _parse_one(sql: str) -> Optional[exp.Expression]:
    from app.db.connection import sqlglot_dialect

    dialect = sqlglot_dialect()
    statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    if not statements:
        return None
    node = statements[0]
    if isinstance(node, exp.Subquery) and isinstance(node.this, exp.Select):
        node = node.this
    return node


def _has_limit(node: exp.Expression) -> bool:
    """节点本身或其集合运算分支是否带 LIMIT。"""
    if node.args.get("limit") is not None:
        return True
    for child in (getattr(node, "this", None), getattr(node, "expression", None)):
        if child is not None and isinstance(child, exp.Expression) and _has_limit(child):
            return True
    return False


@dataclass
class ApprovalVerdict:
    """风险判定结果。

    decision: allow（放行）/ needs_approval（需确认）/ rejected（拒绝）
    reason: 机器可读原因码
    detail: 给人看的补充说明
    """

    decision: str
    reason: str = ""
    detail: str = ""


def assess_risk(sql: str) -> ApprovalVerdict:
    """判定一条 SQL 在多 Agent 链路的风险等级。

    规则（每条都能讲清为什么）：
    - 写操作：分析链路只读，直接拒绝，提示走 /api/query/write 接口
    - SELECT 无 LIMIT：无界扫描可能拖垮连接池，需确认
    - 多表 JOIN：跨表口径与数据量风险，需确认
    - 其余（单表 SELECT 带 LIMIT）：放行
    """
    sql = (sql or "").strip()
    if not sql:
        return ApprovalVerdict("rejected", "empty_sql", "SQL 为空")
    try:
        node = _parse_one(sql)
    except Exception:  # noqa: BLE001 —— 解析失败交由执行层报错，这里不越俎代庖
        return ApprovalVerdict("allow", "parse_deferred", "解析交由执行层处理")
    if node is None:
        return ApprovalVerdict("allow", "parse_deferred", "解析交由执行层处理")

    if isinstance(node, _WRITE_ROOTS):
        return ApprovalVerdict(
            "rejected",
            "write_not_allowed",
            "多 Agent 分析链路只读，写入请使用 /api/query/write 接口",
        )

    # 常量查询（不引用任何真实表，排除 CTE 别名）：不存在扫描风险，即使无 LIMIT 也放行
    ctes = {
        cte.alias_or_name.lower()
        for cte in node.find_all(exp.CTE)
        if cte.alias_or_name
    }
    real_tables = [
        (t.name or "").lower()
        for t in node.find_all(exp.Table)
        if (t.name or "").lower() not in ctes
    ]
    if not real_tables:
        return ApprovalVerdict("allow", "constant_query", "不涉及表扫描的常量查询")

    if isinstance(node, _READ_ROOTS) and not _has_limit(node):
        return ApprovalVerdict(
            "needs_approval", "no_limit", "查询未设置 LIMIT，可能触发无界扫描"
        )

    if list(node.find_all(exp.Join)):
        return ApprovalVerdict(
            "needs_approval", "multi_table_join", "查询涉及多表关联，需确认口径与数据量"
        )

    return ApprovalVerdict("allow", "low_risk", "单表只读查询且带 LIMIT")


class ApprovalStore:
    """冻结待审批的执行计划，短时有效。

    用内存缓存（带 TTL），key 是指纹。确认请求凭指纹取出，重新核对后执行。
    单进程演示足够；多实例部署可换 Redis（后续演进）。
    """

    def __init__(self, ttl: int = 300):
        self._cache = MemoryCache(max_size=2000, default_ttl=ttl)
        self._ttl = ttl

    def freeze(
        self, question: str, sql: str, explanation: str = "", reason: str = "",
        params: Optional[list] = None,
    ) -> str:
        """冻结一条待审批计划，返回指纹。

        params 必须一起冻结：compiler 产出的是 `?` 参数化 SQL，
        确认执行时要靠这份参数绑定，不能重新编译（展示与执行必须一致）。
        """
        fp = sql_fingerprint(sql)
        self._cache.set(
            f"approval:{fp}",
            {
                "question": question,
                "sql": sql,
                "params": list(params or []),
                "explanation": explanation,
                "reason": reason,
                "created_at": time.time(),
            },
            ttl=self._ttl,
        )
        return fp

    def fetch(self, fingerprint: str) -> Optional[dict]:
        return self._cache.get(f"approval:{fingerprint}")

    def verify(self, fingerprint: str) -> bool:
        """取出冻结计划，重新算指纹核对——保证展示与执行一致。"""
        frozen = self.fetch(fingerprint)
        if not frozen:
            return False
        return sql_fingerprint(frozen.get("sql", "")) == fingerprint

    def consume(self, fingerprint: str) -> None:
        self._cache.delete(f"approval:{fingerprint}")


# 全局单例：SQLAgent 与端点共享同一份冻结计划
approval_store = ApprovalStore(ttl=300)


_BASE_DIR = Path(__file__).resolve().parent.parent.parent
_DEFAULT_AUDIT_DIR = _BASE_DIR / "data" / "audit"


def audit_policy_decision(
    *,
    actor: str,
    sql: str,
    decision: str,
    reason: str = "",
    fingerprint: str = "",
    detail: str = "",
) -> None:
    """记录一次审批闸决策（allow / needs_approval / approved / rejected）。

    审计文件不可写时只告警，不阻断业务。
    """
    path = Path(os.getenv("NL2SQL_AUDIT_DIR") or _DEFAULT_AUDIT_DIR) / "policy_decisions.jsonl"
    record = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "trace_id": get_trace_id(),
        "actor": actor,
        "decision": decision,
        "reason": reason,
        "fingerprint": fingerprint,
        "sql": sql,
        "detail": detail,
    }
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError as exc:
        logger.warning("写入审批决策审计失败: {}", exc)
