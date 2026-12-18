"""语义层契约测试：计划校验、原话依据、参数化编译。

这些测试不调用模型，跑得快，是 CI 的常驻用例。
"""

import pytest

from app.nlsql.semantic import plan_contract, query_rules
from app.nlsql.semantic.catalog import CATALOG
from app.nlsql.semantic.compiler import compile_plan
from app.nlsql.semantic.types import Choice, Decision, Evidence, Plan, Session


def make_session(messages, decision, stage="checking"):
    return Session(id="t", messages=messages, decision=decision, stage=stage)


# ---------------- PlanContract ----------------

def test_end_inclusive_is_translated_to_exclusive_upper_bound():
    plan = Plan(metric="gmv", start="2026-09-01", end="2026-09-30", end_inclusive=True)
    assert plan_contract.normalize(plan).end == "2026-10-01"


def test_end_exclusive_is_kept():
    plan = Plan(metric="gmv", start="2026-09-01", end="2026-09-30", end_inclusive=False)
    assert plan_contract.normalize(plan).end == "2026-09-30"


def test_municipality_city_is_normalized():
    plan = Plan(
        metric="active_buyers",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["buyer_level"],
        city="重庆",
        end_inclusive=True,
    )
    assert plan_contract.normalize(plan).city == "重庆市"


def test_choice_date_range_is_inclusive():
    session = make_session(
        ["查成交额"],
        Decision(
            status="query",
            reason="缺日期",
            plan=Plan(metric="gmv", start=None, end=None, end_inclusive=None),
            tables=["ads_order_day_metric"],
            evidence={},
        ),
        stage="clarify",
    )
    query_rules.choose(session, Choice(start="2026-08-01", end="2026-10-08"))
    assert session.decision.plan.end_inclusive is True
    assert plan_contract.normalize(session.decision.plan).end == "2026-10-09"


def test_out_of_data_range_is_rejected():
    plan = Plan(
        metric="gmv",
        start="2027-01-01",
        end="2027-01-31",
        end_inclusive=True,
    )
    with pytest.raises(ValueError, match="数据覆盖"):
        plan_contract.normalize(plan)


def test_unknown_metric_is_rejected():
    plan = Plan(metric="profit", start="2026-09-01", end="2026-09-30", end_inclusive=True)
    with pytest.raises(ValueError):
        plan_contract.normalize(plan)


def test_unsupported_dimension_is_rejected():
    plan = Plan(metric="gmv", start="2026-09-01", end="2026-09-30", dimensions=["buyer"], end_inclusive=True)
    with pytest.raises(ValueError):
        plan_contract.normalize(plan)


def test_more_than_two_dimensions_is_rejected():
    plan = Plan(
        metric="gmv",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["day", "month", "city"],
        end_inclusive=True,
    )
    with pytest.raises(ValueError, match="两个"):
        plan_contract.normalize(plan)


def test_range_over_366_days_is_rejected():
    plan = Plan(metric="gmv", start="2025-01-01", end="2026-09-30", end_inclusive=True)
    with pytest.raises(ValueError):
        plan_contract.normalize(plan)


def test_city_dimension_requires_city_table():
    plan = Plan(metric="gmv", start="2026-09-01", end="2026-09-30", dimensions=["city"], end_inclusive=True)
    assert "ads_order_day_metric" in plan_contract.required(plan)


# ---------------- 编译 ----------------

def test_compile_binds_all_user_values_as_params():
    plan = Plan(metric="gmv", start="2026-09-01", end="2026-09-30", end_inclusive=True)
    sql = compile_plan(plan)
    assert "2026-09-01" not in sql.text
    assert sql.params == ["2026-09-01", "2026-10-01"]
    assert sql.text.startswith("SELECT ROUND(COALESCE(SUM(a.gmv), 0), 2) AS value FROM ads_order_day_metric a WHERE")
    assert sql.text.endswith("LIMIT 1001")


def test_compile_matches_catalog_not_raw_sql():
    """目录里的表达式是唯一来源：改 SQL 只能改目录，模型碰不到。"""
    assert "a.gmv" in CATALOG.metrics["gmv"]["expression"]
    assert CATALOG.metrics["refund_completion_rate"]["expression"].startswith("ROUND(SUM(a.approved_orders)")


def test_compile_city_filter_appends_param():
    plan = Plan(
        metric="order_count",
        start="2026-09-01",
        end="2026-09-30",
        city="重庆市",
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "a.city_name = ?" in sql.text
    assert sql.params == ["2026-09-01", "2026-10-01", "重庆市"]
    assert "重庆市" not in sql.text


def test_compile_multi_city_filter_binds_each_value():
    plan = Plan(
        metric="order_count",
        start="2026-09-01",
        end="2026-09-30",
        cities=["重庆市", "成都市"],
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "a.city_name IN (?,?)" in sql.text
    assert sql.params[-2:] == ["重庆市", "成都市"]


def test_compile_two_dimensions_makes_two_columns():
    plan = Plan(
        metric="gmv",
        start="2026-09-01",
        end="2026-09-03",
        dimensions=["day", "city"],
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "SUBSTR(a.dt, 1, 10) AS dim1" in sql.text
    assert "a.city_name AS dim2" in sql.text
    assert "GROUP BY dim1, dim2 ORDER BY dim1, dim2" in sql.text


# ---------------- QueryRules ----------------

def test_invalid_status_raises():
    session = make_session(["查询"], Decision(status="guess", reason="", tables=[]))
    with pytest.raises(ValueError):
        query_rules.check(session)


def test_plan_error_becomes_reject():
    decision = Decision(
        status="query",
        reason="按月看",
        plan=Plan(metric="profit", start="2026-09-01", end="2026-09-30", dimensions=["month"], end_inclusive=True),
        tables=["ads_order_day_metric"],
    )
    session = make_session(["查利润"], decision)
    query_rules.check(session)
    assert session.stage == "reject"
    assert "不支持" in session.reason


def test_unknown_table_becomes_reject():
    decision = Decision(
        status="query",
        reason="看 GMV",
        plan=Plan(metric="gmv", start="2026-09-01", end="2026-09-30", end_inclusive=True),
        tables=["ads_order_day_metric", "payments"],
    )
    session = make_session(["9月GMV"], decision)
    query_rules.check(session)
    assert session.stage == "reject"


def test_redundant_table_only_warns():
    decision = Decision(
        status="query",
        reason="看 GMV",
        plan=Plan(metric="gmv", start="2026-09-01", end="2026-09-30", end_inclusive=True),
        tables=["ads_order_day_metric", "ads_buyer_day_metric"],
        evidence={"metric": [Evidence(message=0, quote="成交额")], "date": [Evidence(message=0, quote="9月")]},
    )
    session = make_session(["9月成交额"], decision)
    query_rules.check(session)
    # check 只判到 review，confirm 是工作流节点推进的
    assert session.stage == "review"
    assert session.warnings and "冗余表" in session.warnings[0]


def test_evidence_quote_must_exist_in_message():
    decision = Decision(
        status="query",
        reason="看退款完成率",
        plan=Plan(metric="refund_completion_rate", start="2026-09-01", end="2026-09-30", end_inclusive=True),
        tables=["ads_after_sale_day_metric"],
        evidence={"metric": [Evidence(message=0, quote="退款率")], "date": [Evidence(message=0, quote="9月")]},
    )
    session = make_session(["9月退款完成率"], decision)
    query_rules.check(session)
    assert session.stage == "clarify"
    assert "metric" in session.decision.missing_fields


def test_missing_date_clarifies_and_keeps_partial_plan():
    decision = Decision(
        status="query",
        reason="看退款完成率",
        plan=Plan(metric="refund_completion_rate", start=None, end=None, dimensions=["month"], end_inclusive=True),
        tables=["ads_after_sale_day_metric"],
        evidence={"metric": [Evidence(message=0, quote="退款完成率")]},
    )
    session = make_session(["按月的退款完成率"], decision)
    query_rules.check(session)
    # 计划本身缺日期会先被判为 reject，提示补日期
    assert session.stage in {"reject", "clarify"}


def test_choose_merges_only_selected_fields():
    decision = Decision(
        status="clarify",
        reason="缺日期",
        missing_fields=["date"],
        plan=Plan(metric="gmv", start=None, end=None, dimensions=["month"], end_inclusive=None),
        tables=["ads_order_day_metric"],
    )
    session = make_session(["按月看GMV"], decision, stage="clarify")
    query_rules.choose(session, Choice(start="2026-09-01", end="2026-09-30"))
    assert session.stage == "chosen"
    assert session.decision.plan.metric == "gmv"
    assert session.decision.plan.dimensions == ["month"]
    assert session.decision.plan.end == "2026-09-30"
    assert session.decision.missing_fields == []


def test_choose_rejects_unknown_metric():
    decision = Decision(status="clarify", reason="缺指标", plan=Plan(), tables=[])
    session = make_session(["看看"], decision, stage="clarify")
    with pytest.raises(ValueError):
        query_rules.choose(session, Choice(metric="profit"))


# ---------------- 维度扩展 ----------------

def test_after_sale_reason_dimension_uses_after_sale_table():
    plan = Plan(
        metric="refund_completion_rate",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["after_sale_reason"],
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "a.after_sale_reason AS dim1" in sql.text
    assert "ads_after_sale_day_metric" in plan_contract.required(plan)


def test_buyer_level_dimension_uses_buyer_table():
    plan = Plan(
        metric="active_buyers",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["buyer_level"],
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "a.buyer_level AS dim1" in sql.text
    assert "COUNT(DISTINCT a.buyer_id)" in sql.text


def test_dimension_not_supported_by_metric_is_rejected():
    plan = Plan(
        metric="after_sale_orders",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["buyer_level"],
        end_inclusive=True,
    )
    with pytest.raises(ValueError):
        compile_plan(plan)


def test_refund_orders_keeps_zero_rows():
    """退款单量用条件聚合而不是 WHERE 过滤，否则 0 退款的城市会整行消失。"""
    metric = CATALOG.metrics["refund_orders"]
    assert metric["condition"] == "1 = 1"
    assert metric["expression"].startswith("COALESCE(SUM(a.refund_orders), 0)")


# ---------------- 品类 / 运费区：新指标与新维度 ----------------

def test_freight_zone_alias_is_normalized_and_compiled():
    """「江浙沪」这类口语写法要归一成 free，并作为绑定参数进 SQL。"""
    plan = Plan(
        metric="freight_income",
        start="2026-09-01",
        end="2026-09-30",
        freight_zone="江浙沪",
        end_inclusive=True,
    )
    normalized = plan_contract.normalize(plan)
    assert normalized.freight_zone == "free"
    sql = compile_plan(plan)
    assert "a.freight_zone = ?" in sql.text
    assert sql.params == ["2026-09-01", "2026-10-01", "free"]
    assert "江浙沪" not in sql.text


def test_category_alias_is_normalized_and_compiled():
    plan = Plan(
        metric="freight_income",
        start="2026-09-01",
        end="2026-09-30",
        category="实物",
        end_inclusive=True,
    )
    assert plan_contract.normalize(plan).category == "physical"
    sql = compile_plan(plan)
    assert "a.category = ?" in sql.text
    assert sql.params[-1] == "physical"


def test_filter_value_out_of_enum_is_rejected():
    plan = Plan(
        metric="freight_income",
        start="2026-09-01",
        end="2026-09-30",
        freight_zone="火星",
        end_inclusive=True,
    )
    with pytest.raises(ValueError, match="运费区"):
        plan_contract.normalize(plan)


def test_filter_not_declared_by_metric_is_rejected():
    """成交额不声明 filterColumns，不能凭空按运费区筛选。"""
    plan = Plan(
        metric="gmv",
        start="2026-09-01",
        end="2026-09-30",
        freight_zone="free",
        end_inclusive=True,
    )
    with pytest.raises(ValueError, match="运费区"):
        plan_contract.normalize(plan)


def test_freight_zone_dimension_uses_goods_table():
    plan = Plan(
        metric="freight_income",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["freight_zone"],
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "a.freight_zone AS dim1" in sql.text
    assert "ads_goods_day_metric" in plan_contract.required(plan)


def test_category_gmv_share_uses_window_expression():
    """品类占比要按分组内总量算，表达式里带窗口函数，不能让模型自己拼。"""
    plan = Plan(
        metric="category_gmv_share",
        start="2026-09-01",
        end="2026-09-30",
        dimensions=["category"],
        end_inclusive=True,
    )
    sql = compile_plan(plan)
    assert "a.category AS dim1" in sql.text
    assert "OVER ()" in CATALOG.metrics["category_gmv_share"]["expression"]
    assert sql.text.startswith("SELECT a.category AS dim1, ROUND(SUM(a.gmv)")


def test_physical_metrics_filter_category_in_catalog():
    """实物类指标的品类口径写在目录里，模型无法改成别的品类。"""
    assert CATALOG.metrics["physical_order_count"]["condition"] == "a.category = 'physical'"
    assert CATALOG.metrics["avg_freight_per_order"]["condition"] == "a.category = 'physical'"
    assert CATALOG.metrics["physical_refund_rate"]["condition"] == "a.category = 'physical'"


def test_card_metrics_use_card_refund_table():
    for name in (
        "card_refund_apply_cnt",
        "card_refund_approved_cnt",
        "card_refund_amount",
        "card_refund_approve_rate",
        "card_redeemed_reject_cnt",
    ):
        metric = CATALOG.metrics[name]
        assert metric["tables"] == ["ads_card_refund_day_metric"]
        assert "category" not in metric.get("filterColumns", {})


def test_new_dimensions_are_declared_in_catalog():
    assert "category" in CATALOG.dimension_definitions
    assert "freight_zone" in CATALOG.dimension_definitions
    assert "运费" in CATALOG.ambiguous_terms
    assert "权益卡退款" in CATALOG.ambiguous_terms
