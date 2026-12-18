"""取数快路径：不调 LLM，用规则把常见问句直接映射成受控计划。

设计原则是「宁可放过，不可猜错」：只有指标、日期、维度三样都能确定时才返回
Plan，任何一处拿不准就返回 None，由调用方交给语义 planner 判断。

这样就做到：标准问法几十毫秒出确认卡，模糊/未建模的问法走 planner（慢一点但更准）。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Optional

from loguru import logger

from app.nlsql.semantic.catalog import CATALOG
from app.nlsql.semantic.types import Plan

# 维度关键词 → 计划里的维度名。顺序有意义：先匹配更具体的说法。
_DIMENSION_RULES = (
    ("after_sale_reason", ("售后原因", "退款原因", "售后类型")),
    ("buyer_level", ("买家分层", "买家等级", "会员分层", "分层")),
    ("freight_zone", ("运费区", "运费区域", "包邮区")),
    ("category", ("品类", "品类结构")),
    ("city", ("按城市", "各城市", "分城市", "城市维度", "城市")),
    ("month", ("按月", "月度", "每月", "自然月")),
    ("day", ("按天", "按日", "每天", "每日", "日粒度")),
)

# 品类与运费区筛选：快路径不会猜筛选条件，出现这些词就交回 planner，
# 否则「江浙沪包邮订单的运费收入」会被错算成全量运费。
_FILTER_HINTS = ("包邮", "江浙沪", "偏远", "实物", "权益卡", "虚拟")

# 「最近 N 天」这类相对说法：以数据结束日为锚点，而不是系统当天
_RELATIVE_DAYS = re.compile(r"最近\s*(\d{1,3})\s*(?:天|日)")
_RELATIVE_WEEKS = re.compile(r"最近\s*(\d{1,2})\s*(?:周|星期)")

# 2026年8月1日 / 2026-08-01 / 2026/8/1
_DATE_FULL = re.compile(r"(\d{4})\s*[-年/]\s*(\d{1,2})\s*[-月/]\s*(\d{1,2})\s*日?")
# 8月1日（沿用前面出现的年份）
_DATE_MONTH_DAY = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日")

# 「按 X」但 X 不是已建模维度：说明用户要的分组我们没有，不能静默降级成
# 「总量」（那是另一个口径）。命中后交回 planner 判断是澄清还是不支撑。
_UNKNOWN_GROUPING = re.compile(
    r"按\s*(?!天|日|月|城市|售后原因|退款原因|买家分层|买家等级|分层|品类|运费区)"
)

_RANGE_SEPARATORS = ("至", "到", "~", "～", "-", "—", "一直到")

# 8月至9月 / 2026年8月到9月
_MONTH_RANGE = re.compile(
    r"(?:(\d{4})\s*年\s*)?(\d{1,2})\s*月\s*(?:至|到|~|～|-)\s*(\d{1,2})\s*月"
)
# 2026年8月（整月）
_SINGLE_MONTH = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月")


def _data_range() -> tuple[date, date]:
    """语义模型声明的数据区间，作为「最近 N 天」的锚点。"""
    span = CATALOG.data_range or {}
    try:
        return date.fromisoformat(span["start"]), date.fromisoformat(span["end"])
    except (KeyError, TypeError, ValueError):
        today = date.today()
        return today - timedelta(days=30), today


def _metric_hits(question: str) -> dict[str, int]:
    """问句里出现的指标（键 → 最长命中别名长度），用于判断缺指标或指标歧义。"""
    text = question.lower()
    hits: dict[str, int] = {}
    for name, metric in (CATALOG.metrics or {}).items():
        # 指标的中文名（如「成交额」）本身也是合法的问法，不能只认 aliases
        aliases = [metric.get("name") or "", name, *(metric.get("aliases") or [])]
        for alias in aliases:
            if alias and alias.lower() in text:
                hits[name] = max(hits.get(name, 0), len(alias))
    return hits


def _match_metric(question: str) -> Optional[str]:
    """按指标名与别名匹配；命中多个不同指标视为歧义，返回 None。"""
    hits = _metric_hits(question)
    if len(hits) != 1:
        return None
    return next(iter(hits))


def _match_dimension(question: str, metric: str) -> Optional[list[str]]:
    """匹配分组维度；指标不支持的维度直接判为不确定。"""
    supported = set((CATALOG.metric(metric) or {}).get("dimensions") or [])
    for dimension, keywords in _DIMENSION_RULES:
        if any(keyword in question for keyword in keywords):
            return [dimension] if dimension in supported else None
    return ["none"] if "none" in supported else None


def _parse_absolute_range(question: str) -> Optional[tuple[date, date]]:
    """解析绝对日期区间，返回左闭右开的 (start, end)。"""
    full = list(_DATE_FULL.finditer(question))
    if len(full) >= 2:
        start = date(int(full[0].group(1)), int(full[0].group(2)), int(full[0].group(3)))
        end = date(int(full[1].group(1)), int(full[1].group(2)), int(full[1].group(3)))
        return start, end + timedelta(days=1)

    if len(full) == 1:
        item = full[0]
        start = date(int(item.group(1)), int(item.group(2)), int(item.group(3)))
        # 「2026年8月1日至8月5日」：后半个日期省略了年份
        tail = question[item.end():]
        month_day = _DATE_MONTH_DAY.search(tail)
        if month_day:
            between = tail[: month_day.start()]
            if any(sep in between for sep in _RANGE_SEPARATORS):
                end = date(start.year, int(month_day.group(1)), int(month_day.group(2)))
                if end < start:  # 跨年
                    end = date(start.year + 1, int(month_day.group(1)), int(month_day.group(2)))
                return start, end + timedelta(days=1)
        return start, start + timedelta(days=1)

    month_days = _DATE_MONTH_DAY.findall(question)
    if len(month_days) >= 2:
        _, lower = _data_range()
        year = lower.year
        start = date(year, int(month_days[0][0]), int(month_days[0][1]))
        end = date(year, int(month_days[1][0]), int(month_days[1][1]))
        if end < start:
            end = date(year + 1, int(month_days[1][0]), int(month_days[1][1]))
        return start, end + timedelta(days=1)

    # 月区间：8月至9月
    month_range = _MONTH_RANGE.search(question)
    if month_range:
        _, lower = _data_range()
        year = int(month_range.group(1) or lower.year)
        first, last = int(month_range.group(2)), int(month_range.group(3))
        start = date(year, first, 1)
        end_year, end_month = (year + 1, last) if last < first else (year, last)
        next_month = date(end_year + (end_month == 12), end_month % 12 + 1, 1)
        return start, next_month

    # 单月：2026年8月
    single_month = _SINGLE_MONTH.search(question)
    if single_month:
        year, month = int(single_month.group(1)), int(single_month.group(2))
        if not 1 <= month <= 12:
            return None
        start = date(year, month, 1)
        return start, date(year + (month == 12), month % 12 + 1, 1)

    return None


def _parse_relative_range(question: str) -> Optional[tuple[date, date]]:
    """「最近 N 天 / N 周」以数据结束日为锚点。"""
    match = _RELATIVE_DAYS.search(question)
    if match:
        days = int(match.group(1))
        if not 1 <= days <= 400:
            return None
        _, anchor = _data_range()
        return anchor - timedelta(days=days - 1), anchor + timedelta(days=1)

    match = _RELATIVE_WEEKS.search(question)
    if match:
        weeks = int(match.group(1))
        if not 1 <= weeks <= 60:
            return None
        _, anchor = _data_range()
        return anchor - timedelta(days=weeks * 7 - 1), anchor + timedelta(days=1)
    return None


def suggest_range(question: str) -> Optional[tuple[str, str]]:
    """只解析问题里的时间说法，返回含末日的日期区间，供澄清卡预填。"""
    span = _parse_absolute_range(question or "") or _parse_relative_range(question or "")
    if not span:
        return None
    start, end = span
    return start.isoformat(), (end - timedelta(days=1)).isoformat()


def diagnose(question: str) -> dict:
    """规则诊断「口径缺什么」，供澄清卡直接使用（不调 LLM，毫秒级）。

    只判断指标与时间两件必需项：维度不支持这类问题交给 planner 决定，
    避免把「语义模型没建模但模型写得出 SQL」的问题误判成需要澄清。
    """
    text = (question or "").strip()
    hits = _metric_hits(text)
    missing: list[str] = []
    reasons: list[str] = []

    metric: Optional[str] = None
    if not hits:
        missing.append("metric")
        reasons.append("没有识别到明确的指标口径（例如成交额、订单量、退款率）")
    elif len(hits) > 1:
        names = "、".join((CATALOG.metric(key) or {}).get("name") or key for key in hits)
        missing.append("metric")
        reasons.append(f"同时出现了多个指标（{names}），需要确认看哪一个")
    else:
        metric = next(iter(hits))

    span = _parse_absolute_range(text) or _parse_relative_range(text)
    suggested = None
    if not span:
        missing.append("date")
        reasons.append("没有识别到查询时间范围")
    else:
        lower, upper = _data_range()
        if span[0] < lower or span[1] > upper + timedelta(days=1):
            missing.append("date")
            reasons.append(f"时间超出数据范围（{lower.isoformat()} 至 {upper.isoformat()}）")
        else:
            suggested = {"start": span[0].isoformat(),
                         "end": (span[1] - timedelta(days=1)).isoformat()}

    dimensions = _match_dimension(text, metric) if metric else None
    return {
        "missing": missing,
        "reason": "；".join(reasons) + "。" if reasons else "",
        "metric": metric,
        "dimensions": dimensions or [],
        "suggested": suggested,
    }


def fast_plan(question: str) -> Optional[Plan]:
    """尝试用规则得到一个可直接编译的受控计划；拿不准就返回 None。"""
    text = (question or "").strip()
    if not text:
        return None

    metric = _match_metric(text)
    if not metric:
        return None

    # 提到品类 / 运费区的问句需要筛选条件，规则快路径不猜筛选，交给 planner
    if any(hint in text for hint in _FILTER_HINTS):
        logger.info("取数快路径放弃：问句含品类或运费区筛选，交回语义规划")
        return None

    dimensions = _match_dimension(text, metric)
    if dimensions is None:
        return None

    # 「按买家姓名」这类未建模维度：不能让规则算成「总量」蒙混过关
    if dimensions == ["none"] and _UNKNOWN_GROUPING.search(text):
        logger.info("取数快路径放弃：问句含未建模的分组维度，交回语义规划")
        return None

    span = _parse_absolute_range(text) or _parse_relative_range(text)
    if not span:
        return None
    start, end = span

    lower, upper = _data_range()
    if start < lower or end > upper + timedelta(days=1):
        return None  # 超出数据区间，交给 LLM 去解释/拒绝

    plan = Plan(
        metric=metric,
        start=start.isoformat(),
        end=end.isoformat(),
        dimensions=dimensions,
        end_inclusive=False,
    )
    logger.info("取数快路径命中: metric={} dims={} {}~{}", metric, dimensions, start, end)
    return plan
