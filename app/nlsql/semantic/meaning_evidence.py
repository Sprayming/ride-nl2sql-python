"""口径与日期证据判定：模型说什么不算数，原文能对上才算。

对照 ride-nl2sql-java 的 MeaningEvidence.java：
- 歧义词（销售/GMV/单量等）不能被默认口径替代，必须追问或用户点选；
- 否定/互斥表达（“不是 GMV”“不要按销售额”）不构成口径依据；
- 最近一次明确谈到的指标覆盖更早的消息；
- 日期证据必须能被 DateEvidence 解析，且与计划区间完全一致，不能只凭“8月”字样。
"""

from __future__ import annotations

import re
from typing import List

from app.nlsql.semantic.catalog import Catalog
from app.nlsql.semantic.date_evidence import Range, parse
from app.nlsql.semantic.types import Session

_NEGATION = re.compile(r"不是|并非|不要按|不按|而非|或者")

# 明确口径的关键词：出现这些词才允许跳过追问。
_EXPLICIT_RULES = (
    ("redemption_rate", re.compile(r"核销率")),
    ("cancel_rate", re.compile(r"取消率|取消订单占比|订单取消率")),
    ("avg_order_amount", re.compile(r"客单价|平均订单金额|单均价|每单收入")),
    ("active_drivers", re.compile(r"活跃司机|出车司机|接单司机|购卡司机|买卡司机")),
    ("coupon_issued", re.compile(r"发券量|发券数|发放量|券发放数|发放数量|购卡人数|购卡量|买卡人数")),
    ("coupon_used", re.compile(r"核销数|已核销张数|核销量|用券数|使用张数|核销人数|用券人数")),
    ("order_count", re.compile(r"已完成订单数|完成订单数|已完成订单量|完成订单量|完成单量")),
    ("gmv", re.compile(r"成交额|成交金额|交易额|流水|营收")),
)


def explicit_metric(text: str) -> str | None:
    for metric, pattern in _EXPLICIT_RULES:
        if pattern.search(text):
            return metric
    return None


def metric(session: Session, catalog: Catalog) -> bool:
    """指标依据是否成立：用户明确说了口径，或点选补齐后才算数。"""
    plan = session.decision.plan if session.decision else None
    if plan is None:
        return False
    if session.choice.metric is not None:
        return session.choice.metric == plan.metric

    # 最近一次谈到口径的用户消息覆盖旧口径；只补日期不使旧歧义重新生效。
    for text in reversed(session.messages):
        lowered = text.lower()
        ambiguous = any(
            term and term.lower() in lowered for term in catalog.ambiguous_terms
        )
        explicit = explicit_metric(text)
        if (ambiguous or explicit is not None) and _NEGATION.search(text):
            return False
        if explicit is not None:
            return explicit == plan.metric
        if ambiguous:
            return False
    return True


def date(session: Session) -> bool:
    """日期依据必须解析成区间，并与计划完全一致。"""
    plan = session.decision.plan if session.decision else None
    if plan is None:
        return False
    if session.choice.start is not None:
        return session.choice.start == plan.start and session.choice.end == plan.end

    quotes = (session.decision.evidence or {}).get("date") or []
    parsed: List[Range] = []
    for item in quotes:
        if item.message is None or not (0 <= item.message < len(session.messages)):
            continue
        quote_range = parse(item.quote)
        if quote_range is None:
            continue
        message_range = parse(session.messages[item.message])
        if quote_range.matches(plan) and message_range is not None and message_range.matches(plan):
            parsed.append(quote_range)
    return bool(parsed)
