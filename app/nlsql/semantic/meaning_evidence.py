"""口径与日期证据判定：模型说什么不算数，原文能对上才算。

对照 ecom-nl2sql-java 的 MeaningEvidence.java：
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
# 品类 / 实物 / 运费 / 权益卡这几组更具体的说法必须排在全站退款率、退款金额、成交额前面，
# 否则「实物退款率」会被「退款率」先命中、「品类成交额占比」会被「成交额」先命中。
_EXPLICIT_RULES = (
    ("category_gmv_share", re.compile(r"品类GMV占比|品类成交额占比|品类占比|品类结构占比")),
    ("category_gmv", re.compile(r"品类成交额|品类GMV|品类销售额")),
    ("physical_refund_rate", re.compile(r"实物退款率|实物退货率|实物退款单占比")),
    ("physical_order_count", re.compile(r"实物订单量|实物单量|实物订单数|实物商品订单量")),
    ("avg_freight_per_order", re.compile(r"单均运费|平均运费|每单运费|单笔运费")),
    ("freight_income", re.compile(r"运费收入|运费金额|运费合计|运费总额")),
    ("card_refund_apply_cnt", re.compile(r"权益卡退款申请量|权益卡退款申请数|卡片退款申请量")),
    ("card_refund_approved_cnt", re.compile(r"权益卡退款通过量|权益卡退款通过数")),
    ("card_refund_amount", re.compile(r"权益卡退款金额|权益卡退款额")),
    ("card_refund_approve_rate", re.compile(r"权益卡退款通过率|权益卡退款成功率|卡片退款通过率")),
    ("card_redeemed_reject_cnt", re.compile(r"核销后拒退量|核销后拒退|已核销拒退量")),
    ("refund_completion_rate", re.compile(r"退款完成率|售后通过率|审批通过率")),
    ("refund_rate", re.compile(r"退款率|退款单占比|退款订单占比")),
    ("avg_order_amount", re.compile(r"客单价|平均订单金额|单均价|每单金额")),
    ("active_buyers", re.compile(r"下单买家|活跃买家|买家数|成交买家")),
    ("refund_amount", re.compile(r"退款金额|退款额|退款总额|退了多少钱")),
    ("after_sale_orders", re.compile(r"售后单量|售后单数|售后笔数")),
    ("refund_orders", re.compile(r"退款单量|退款单数|退款笔数|退款订单数")),
    ("order_count", re.compile(r"成交订单数|成交订单量|成交单量|订单笔数")),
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
