"""工作流测试：不调用模型，用假规划器跑通「确认 → 执行」与「澄清 → 点选」。

对应小哲的 WorkflowTest：验证图上的每条边，以及执行节点只接受 approved。
"""

import sqlite3

import pytest
from langgraph.types import Command

from app.nlsql.semantic import executor as executor_mod
from app.nlsql.semantic import workflow
from app.nlsql.semantic.types import Choice, Decision, Evidence, Plan, Session


@pytest.fixture()
def db(tmp_path):
    path = tmp_path / "demo.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE ads_city_day_metric (
            dt TEXT, brand TEXT, city_name TEXT,
            gmv REAL, order_count REAL, cancelled_orders REAL
        );
        INSERT INTO ads_city_day_metric VALUES
            ('2026-09-05', 'b1', '上海', 100.0, 4, 0),
            ('2026-09-06', 'b1', '上海', 200.0, 6, 0);
        """
    )
    conn.commit()
    conn.close()
    return path


def _patch_planner(monkeypatch, decisions):
    """按顺序返回预设决策，模拟模型的多次调用。"""
    items = list(decisions)
    monkeypatch.setattr(workflow, "safe_interpret", lambda session: items.pop(0) if items else Decision(status="reject", reason="无更多预设"))


def _patch_executor(monkeypatch, db_path):
    real = executor_mod.execute
    monkeypatch.setattr(
        workflow.executor, "execute", lambda text, params: real(text, params, db_path=db_path)
    )


def _query_decision(message_index=0, date_quote="9月"):
    return Decision(
        status="query",
        reason="按 9 月统计 GMV",
        plan=Plan(metric="gmv", start="2026-09-01", end="2026-09-30", end_inclusive=True),
        tables=["ads_city_day_metric"],
        evidence={
            "metric": [Evidence(message=0, quote="成交额")],
            "date": [Evidence(message=message_index, quote=date_quote)],
        },
    )


def _run(graph, session):
    cfg = {"configurable": {"thread_id": session.id}}
    graph.invoke({"session": session.model_dump()}, cfg)
    return cfg


def _state(graph, cfg):
    return Session.model_validate(graph.get_state(cfg).values["session"])


def _continue_if_gated(graph, cfg):
    """gate 节点会把 approved/pending 挂起，锁外再 resume 一次才执行重活。"""
    if _state(graph, cfg).stage in ("approved", "pending"):
        graph.invoke(Command(resume={"continue": True}), cfg)


def test_confirm_then_execute(monkeypatch, db):
    _patch_planner(monkeypatch, [_query_decision()])
    _patch_executor(monkeypatch, db)
    graph = workflow.build_graph()
    cfg = _run(graph, Session(id="s1", messages=["查9月成交额"]))

    pending = _state(graph, cfg)
    assert pending.stage == "confirm"
    assert pending.decision.plan.start == "2026-09-01"

    graph.invoke(Command(resume={"action": "confirm"}), cfg)
    assert _state(graph, cfg).stage == "approved"
    assert _state(graph, cfg).executions == 0
    assert graph.get_state(cfg).next == ("gate",)

    _continue_if_gated(graph, cfg)
    done = _state(graph, cfg)
    assert done.stage == "done"
    assert done.executions == 1
    assert done.rows[0][0] == 300.0
    assert done.sql.startswith("SELECT ROUND(COALESCE(SUM(a.gmv), 0), 2) AS value")
    assert "2026-09-01" not in done.sql


def test_clarify_choice_then_confirm(monkeypatch, db):
    clarify = Decision(
        status="clarify",
        reason="缺日期",
        missing_fields=["date"],
        plan=Plan(metric="gmv", start=None, end=None, end_inclusive=None),
        tables=["ads_city_day_metric"],
        evidence={"metric": [Evidence(message=0, quote="成交额")]},
    )
    _patch_planner(monkeypatch, [clarify])
    _patch_executor(monkeypatch, db)
    graph = workflow.build_graph()
    cfg = _run(graph, Session(id="s2", messages=["查 成交额"]))
    assert _state(graph, cfg).stage == "clarify"

    graph.invoke(
        Command(resume={"action": "choice", "choice": Choice(start="2026-09-01", end="2026-09-30").model_dump()}),
        cfg,
    )
    after_choice = _state(graph, cfg)
    assert after_choice.stage == "confirm"
    assert after_choice.decision.plan.start == "2026-09-01"

    graph.invoke(Command(resume={"action": "confirm"}), cfg)
    _continue_if_gated(graph, cfg)
    assert _state(graph, cfg).stage == "done"


def test_regenerate_calls_planner_again(monkeypatch, db):
    first = Decision(
        status="clarify",
        reason="缺日期",
        missing_fields=["date"],
        plan=Plan(metric="gmv", start=None, end=None, end_inclusive=None),
        tables=["ads_city_day_metric"],
        evidence={"metric": [Evidence(message=0, quote="成交额")]},
    )
    _patch_planner(monkeypatch, [first, _query_decision(message_index=1)])
    _patch_executor(monkeypatch, db)
    graph = workflow.build_graph()
    cfg = _run(graph, Session(id="s3", messages=["查 成交额"]))
    assert _state(graph, cfg).stage == "clarify"

    graph.invoke(Command(resume={"action": "message", "text": "9月的成交额"}), cfg)
    _continue_if_gated(graph, cfg)
    state = _state(graph, cfg)
    assert state.stage == "confirm"
    assert state.revision == 1
    assert state.messages[-1] == "9月的成交额"


def test_reject_stops_without_execution(monkeypatch, db):
    reject = Decision(status="reject", reason="不支持预测类问题", tables=[], evidence={})
    _patch_planner(monkeypatch, [reject])
    _patch_executor(monkeypatch, db)
    graph = workflow.build_graph()
    cfg = _run(graph, Session(id="s4", messages=["预测下个月 GMV"]))

    state = _state(graph, cfg)
    assert state.stage == "reject"
    assert state.executions == 0
    assert graph.get_state(cfg).next == ()


def test_execute_node_refuses_unapproved_stage():
    with pytest.raises(RuntimeError):
        workflow._sql_execute_node({"session": Session(id="x", stage="confirm").model_dump()})


def test_reply_guard_rejects_stale_revision_and_wrong_stage():
    confirm_card = Session(id="x", stage="confirm", revision=3)
    workflow._check_reply(confirm_card, "confirm", 3)
    with pytest.raises(workflow.SessionConflictError):
        workflow._check_reply(confirm_card, "confirm", 2)

    clarify_card = Session(id="y", stage="clarify", revision=1)
    with pytest.raises(workflow.SessionStateError):
        workflow._check_reply(clarify_card, "confirm", 1)

    finished = Session(id="z", stage="done", revision=5)
    with pytest.raises(workflow.SessionConflictError):
        workflow._check_reply(finished, "confirm", 5)


def test_reply_increments_revision_and_carries_choice_context():
    session = Session(
        id="r",
        stage="clarify",
        revision=0,
        messages=["原问题"],
        choice=Choice(start="2026-09-01", end="2026-09-30"),
    )
    workflow._apply_reply(session, {"action": "message", "text": "改成 9 月"})
    assert session.revision == 1
    assert session.messages[-1] == "改成 9 月"
    assert "此前本人选择的口径和日期" in session.messages[-2]
    assert session.choice.metric is None and session.choice.start is None

