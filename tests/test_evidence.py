"""日期与口径证据测试：对应 Java 版 DateEvidence / MeaningEvidence 的教学用例。"""

from datetime import date

from app.nlsql.semantic import query_rules
from app.nlsql.semantic.date_evidence import parse
from app.nlsql.semantic.types import Choice, Decision, Evidence, Plan, Session


def make_session(messages, decision):
    return Session(id="evidence", messages=messages, decision=decision)


# ---------------- DateEvidence ----------------

def test_parse_month_and_day_ranges():
    assert parse("2026年11月") == parse("2026年11月1日至11月30日")
    month = parse("2026年11月")
    assert (month.start, month.end) == (date(2026, 11, 1), date(2026, 12, 1))

    week = parse("2026年11月1日至11月7日")
    assert (week.start, week.end) == (date(2026, 11, 1), date(2026, 11, 8))


def test_parse_iso_quarter_and_year():
    iso = parse("2026-11-01至2026-11-20")
    assert (iso.start, iso.end) == (date(2026, 11, 1), date(2026, 11, 21))

    quarter = parse("2026年第四季度")
    assert (quarter.start, quarter.end) == (date(2026, 10, 1), date(2027, 1, 1))

    year = parse("2026年全年")
    assert (year.start, year.end) == (date(2026, 1, 1), date(2027, 1, 1))


def test_parse_relative_dates():
    today = parse("今天")
    assert (today.start, today.end) == (date(2026, 10, 8), date(2026, 10, 9))

    month = parse("本月")
    assert (month.start, month.end) == (date(2026, 10, 1), date(2026, 11, 1))


def test_discrete_or_non_date_text_is_not_a_range():
    assert parse("2026年11月1日和11月7日") is None
    assert parse("2026年11月1日、11月7日") is None
    assert parse("退款率") is None

# ---------------- MeaningEvidence ----------------

def test_ambiguous_sales_term_requires_clarification_then_choice_resolves():
    plan = Plan(
        metric="gmv",
        start="2026-08-01",
        end="2026-08-31",
        dimensions=["day"],
        end_inclusive=True,
    )
    decision = Decision(
        status="query",
        reason="教学模拟",
        plan=plan,
        tables=["ads_order_day_metric"],
        evidence={
            "metric": [Evidence(message=0, quote="销售额")],
            "date": [Evidence(message=0, quote="2026年8月")],
            "dimension": [Evidence(message=0, quote="按天")],
        },
    )
    session = make_session(["2026年8月销售额按天统计"], decision)

    query_rules.check(session)
    assert session.stage == "clarify"
    assert "metric" in (session.decision.missing_fields or [])

    query_rules.choose(session, Choice(metric="gmv", start=None, end=None))
    query_rules.check(session)
    assert session.stage == "review"
    assert session.decision.plan.dimensions == ["day"]


def test_negated_metric_is_not_evidence():
    plan = Plan(
        metric="refund_completion_rate",
        start="2026-09-01",
        end="2026-09-30",
        end_inclusive=True,
    )
    decision = Decision(
        status="query",
        reason="看退款完成率",
        plan=plan,
        tables=["ads_after_sale_day_metric"],
        evidence={
            "metric": [Evidence(message=0, quote="退款完成率")],
            "date": [Evidence(message=0, quote="2026年9月")],
        },
    )
    session = make_session(["不要按销售额，我要退款完成率"], decision)
    query_rules.check(session)
    assert session.stage == "clarify"
    assert "metric" in (session.decision.missing_fields or [])


def test_latest_message_overrides_earlier_ambiguous_term():
    plan = Plan(
        metric="refund_completion_rate",
        start="2026-09-01",
        end="2026-09-30",
        end_inclusive=True,
    )
    decision = Decision(
        status="query",
        reason="看退款完成率",
        plan=plan,
        tables=["ads_after_sale_day_metric"],
        evidence={
            "metric": [Evidence(message=1, quote="退款完成率")],
            "date": [Evidence(message=0, quote="2026年9月")],
        },
    )
    session = make_session(["2026年9月销售额", "按退款完成率看"], decision)
    query_rules.check(session)
    assert session.stage == "review"


def test_date_quote_must_match_plan_range():
    plan = Plan(
        metric="gmv",
        start="2026-09-01",
        end="2026-09-30",
        end_inclusive=True,
    )
    decision = Decision(
        status="query",
        reason="看成交额",
        plan=plan,
        tables=["ads_order_day_metric"],
        evidence={
            "metric": [Evidence(message=0, quote="成交额")],
            "date": [Evidence(message=0, quote="8月")],
        },
    )
    session = make_session(["2026年8月成交额"], decision)
    query_rules.check(session)
    assert session.stage == "clarify"
    assert "date" in (session.decision.missing_fields or [])
