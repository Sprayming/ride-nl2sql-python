"""语义编译器：计划 → 参数化 SQL。

对照 ecom-nl2sql-java 的 SemanticSqlCompiler.java。三条铁律：
1. 指标表达式只来自目录，模型永远碰不到 SQL 文本；
2. 所有用户值（日期、城市）都走 `?` 绑定，不存在拼接；
3. 只产出 SELECT，且强制 LIMIT 1001，超量由执行器报错。

支持最多两个分组维度：每个维度单独成列（dim1、dim2）。
day/month 的截断写法、LIMIT/TOP 的位置、日期比较是否需要 cast，都由
DialectProfile 决定，从而兼容 MySQL / SQLite / PostgreSQL / SQL Server，
且不触碰指标表达式（表达式仍只来自 semantic-model.json）。
"""

from __future__ import annotations

from app.nlsql.semantic import plan_contract
from app.nlsql.semantic.catalog import CATALOG, Catalog
from app.nlsql.semantic.dialects import DialectProfile, get_profile
from app.nlsql.semantic.types import Plan, Sql

# 比业务上限多 1 行：拿到 1001 行才能确定「超过 1000 行」，由执行器拒绝
LIMIT_WITH_PROBE = 1001


def _dimension_expression(
    dimension: str, metric: dict, time_column: str, profile: DialectProfile
) -> str | None:
    if dimension == "day":
        return profile.truncate_day(time_column)
    if dimension == "month":
        return profile.truncate_month(time_column)
    return (metric.get("groups") or {}).get(dimension)


def compile_plan(
    plan: Plan,
    catalog: Catalog = CATALOG,
    dialect: DialectProfile | str | None = None,
) -> Sql:
    """把一个已校验的计划编译成参数化 SQL。

    dialect 可传 DialectProfile 实例或方言名（'mysql'/'sqlite'/'postgres'/'mssql'）；
    不传时读 settings.db_driver。
    """
    profile = dialect if isinstance(dialect, DialectProfile) else get_profile(dialect)
    plan = plan_contract.normalize(plan, catalog)
    metric = catalog.metric(plan.metric)
    if metric is None:  # normalize 已保证存在，这里是防御性兜底
        raise ValueError("未知指标")

    source = metric["source"]
    value = metric["expression"]
    time_column = metric["timeColumn"]
    params: list = [plan.start, plan.end]

    dimensions = plan.dimensions or []
    dimension_joins = metric.get("dimensionJoins") or {}
    groups = metric.get("groups") or {}

    # 分组与城市筛选各自需要的关联表去重后全部拼上
    joins: list[str] = []
    for dimension in dimensions:
        join = dimension_joins.get(dimension)
        if join and join not in joins:
            joins.append(join)
    if plan_contract.has_city_filter(plan):
        city_join = dimension_joins.get("city")
        if city_join and city_join not in joins:
            joins.append(city_join)

    # 每个维度单独成列，支持「天 × 城市」这类交叉分组
    selects: list[str] = []
    group_aliases: list[str] = []
    for index, dimension in enumerate(dimensions):
        expression = _dimension_expression(dimension, metric, time_column, profile)
        if expression is None:
            raise ValueError(f"不支持该分组：{dimension}")
        alias = f"dim{index + 1}"
        selects.append(f"{expression} AS {alias}")
        group_aliases.append(alias)

    city_column = groups.get("city", "city_name")
    where = (
        f"{metric['condition']}"
        f" AND {profile.date_predicate(time_column, '>=')}"
        f" AND {profile.date_predicate(time_column, '<')}"
    )
    if plan.city:
        where += f" AND {city_column} = ?"
        params.append(plan.city)
    elif plan.cities:
        placeholders = ",".join("?" for _ in plan.cities)
        where += f" AND {city_column} IN ({placeholders})"
        params.extend(plan.cities)

    # 品类 / 运费区筛选：列名同样只来自目录（filterColumns），值全部走占位符
    filter_columns = metric.get("filterColumns") or {}
    for field in ("category", "freight_zone"):
        filter_value = getattr(plan, field)
        if not filter_value:
            continue
        column = filter_columns.get(field)
        if not column:
            raise ValueError(f"不支持该筛选：{field}")
        where += f" AND {column} = ?"
        params.append(filter_value)

    select = ", ".join(selects) + ", " if selects else ""
    grouping = (
        f" GROUP BY {', '.join(group_aliases)} ORDER BY {', '.join(group_aliases)}"
        if group_aliases
        else ""
    )
    from_clause = " ".join([source] + joins).strip()

    text = (
        f"SELECT {profile.top_prefix(LIMIT_WITH_PROBE)}"
        f"{select}{value} AS value FROM {from_clause} "
        f"WHERE {where}{grouping}{profile.tail_limit(LIMIT_WITH_PROBE)}"
    )
    return Sql(text=text, params=params)
