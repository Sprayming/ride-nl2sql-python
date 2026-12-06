"""计划的归一化与合法性校验。

对照 ride-nl2sql-java 的 PlanContract.java，函数一一对应：
- normalize：把「末日是否包含」翻译成排他末日，归一化维度与城市，再校验
- validate：指标存在、最多两个维度、日期 1~366 天、城市筛选可用
- required：这个计划最少需要哪些业务表
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Set

from app.nlsql.semantic.catalog import CATALOG, Catalog
from app.nlsql.semantic.types import Plan

MAX_RANGE_DAYS = 366

# 模型经常省略“市”字；四个直辖市在宽表里带“市”，这里统一补齐
_MUNICIPALITIES = {"北京": "北京市", "上海": "上海市", "天津": "天津市", "重庆": "重庆市"}


def _normalize_city(value):
    if value is None:
        return None
    text = str(value).strip()
    return _MUNICIPALITIES.get(text, text)


def _normalize_cities(values):
    if not values:
        return values
    return [_normalize_city(value) for value in values]
MAX_DIMENSIONS = 2


def normalize(plan: Plan, catalog: Catalog = CATALOG) -> Plan:
    """把用户语义的末日换算成排他上界，并做一次完整校验。

    与 Java 版一致：end 保留用户末日 + end_inclusive=true，程序把 end 加一天，
    最终进入 SQL 的始终是 `time < end`；空维度列表等价于不分组。
    """
    if plan.end_inclusive is None:
        raise ValueError("缺少日期末日包含标记")
    if not plan.start or not plan.end:
        raise ValueError("缺少日期范围")

    end = date.fromisoformat(plan.end)
    if plan.end_inclusive:
        end = end + timedelta(days=1)

    cities = _normalize_cities(plan.cities) or None
    dimensions = [item for item in (plan.dimensions or []) if item and item != "none"]
    normalized = Plan(
        metric=plan.metric,
        start=plan.start,
        end=end.isoformat(),
        dimensions=dimensions,
        city=_normalize_city(plan.city),
        cities=cities,
        end_inclusive=False,
    )
    validate(normalized, catalog)
    return normalized


def validate(plan: Plan, catalog: Catalog = CATALOG) -> None:
    metric = catalog.metric(plan.metric)
    if metric is None:
        raise ValueError("不支持该指标")

    dimensions = plan.dimensions or []
    if len(dimensions) > MAX_DIMENSIONS:
        raise ValueError("最多支持两个分组维度")
    supported = metric.get("dimensions", [])
    for dimension in dimensions:
        if dimension not in supported:
            raise ValueError("不支持该指标或分组")

    days = (date.fromisoformat(plan.end) - date.fromisoformat(plan.start)).days
    if days <= 0 or days > MAX_RANGE_DAYS:
        raise ValueError("日期范围须为 1 至 366 天")

    data_range = catalog.data_range or {}
    if data_range.get("start") and data_range.get("end"):
        data_start = date.fromisoformat(data_range["start"])
        data_end = date.fromisoformat(data_range["end"])
        start = date.fromisoformat(plan.start)
        end = date.fromisoformat(plan.end)
        if start > data_end or end <= data_start:
            raise ValueError(
                f"日期超出数据覆盖范围：{data_range['start']} 至 {data_range['end']}"
            )

    # 城市筛选能力看 groups / dimensionTables：卡券与司机宽表自带 city_name，
    # 不需要额外观表，dimensionJoins 为空不代表不支持城市筛选。
    city_supported = "city" in (metric.get("groups") or {}) or "city" in (
        metric.get("dimensionTables") or {}
    )
    if plan.city is not None:
        if not str(plan.city).strip() or not city_supported:
            raise ValueError("不支持该城市筛选")
    if plan.cities:
        if any(not str(item or "").strip() for item in plan.cities) or not city_supported:
            raise ValueError("不支持该多城市筛选")
        if plan.city is not None:
            raise ValueError("单个城市与多城市不能同时指定")

    snapshot = metric.get("snapshotDate")
    if snapshot and not (plan.start == snapshot and days == 1):
        raise ValueError("该日期没有受支持的快照")


def has_city_filter(plan: Plan) -> bool:
    return plan.city is not None or bool(plan.cities)


def required(plan: Plan, catalog: Catalog = CATALOG) -> Set[str]:
    """计划必需的业务表；分组和城市筛选涉及的维度表都要带上。"""
    metric = catalog.metric(plan.metric)
    if metric is None:
        return set()
    tables = set(metric.get("tables", []))
    dimension_tables = metric.get("dimensionTables") or {}
    for dimension in plan.dimensions or []:
        table = dimension_tables.get(dimension)
        if table:
            tables.add(table)
    city_table = dimension_tables.get("city")
    if has_city_filter(plan) and city_table:
        tables.add(city_table)
    return tables
