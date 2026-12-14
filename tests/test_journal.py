"""执行 journal（可恢复步骤日志）的测试。

覆盖两层：
1. ExecutionJournal 的落盘与 recover（重放事件算状态、租约过期判 stuck）
2. 端到端：orchestrator 跑编排时写 journal，execution_id 透传，recover 能还原进度
"""

import asyncio
from unittest.mock import patch

import pytest

from app.agent.journal import ExecutionJournal


@pytest.fixture
def journal(tmp_path):
    return ExecutionJournal(path=tmp_path / "journal.jsonl", lease_seconds=60)


class TestJournalRecover:
    def test_all_done(self, journal):
        eid = "e1"
        journal.start_execution(eid, actor="tester", question="q")
        journal.step_started(eid, "SQLAgent")
        journal.step_finished(eid, "SQLAgent")
        journal.step_started(eid, "AnalysisAgent")
        journal.step_finished(eid, "AnalysisAgent")
        journal.finish_execution(eid, status="done")

        r = journal.recover(eid)
        assert r["status"] == "done"
        assert r["completed"] == ["SQLAgent", "AnalysisAgent"]
        assert r["resume_from"] is None
        assert r["actor"] == "tester"

    def test_stuck_when_lease_expired(self, tmp_path):
        # 租约极短：started 之后立刻过期，且无完成事件 → stuck（崩溃点）
        j = ExecutionJournal(path=tmp_path / "j.jsonl", lease_seconds=-1)
        eid = "e2"
        j.start_execution(eid)
        j.step_started(eid, "SQLAgent")
        j.step_finished(eid, "SQLAgent")
        j.step_started(eid, "AnalysisAgent")  # 崩在这一步，没有 finished

        r = j.recover(eid)
        assert r["status"] == "stuck"
        assert r["completed"] == ["SQLAgent"]
        assert r["resume_from"] == "AnalysisAgent"
        statuses = {s["step"]: s["status"] for s in r["steps"]}
        assert statuses["AnalysisAgent"] == "stuck"

    def test_failed_step(self, journal):
        eid = "e3"
        journal.start_execution(eid)
        journal.step_started(eid, "SQLAgent")
        journal.step_failed(eid, "SQLAgent", error="boom")
        journal.finish_execution(eid, status="error", detail="SQLAgent")

        r = journal.recover(eid)
        assert r["status"] == "error"
        assert r["resume_from"] == "SQLAgent"

    def test_blocked_step(self, journal):
        eid = "e4"
        journal.start_execution(eid)
        journal.step_started(eid, "SQLAgent")
        journal.step_blocked(eid, "SQLAgent", detail="no_limit")
        journal.finish_execution(eid, status="needs_approval", detail="no_limit")

        r = journal.recover(eid)
        assert r["status"] == "needs_approval"
        assert {s["step"]: s["status"] for s in r["steps"]}["SQLAgent"] == "blocked"

    def test_unknown_execution(self, journal):
        r = journal.recover("nonexistent")
        assert r["status"] == "unknown"
        assert r["event_count"] == 0

    def test_isolation_between_executions(self, journal):
        journal.start_execution("a")
        journal.step_started("a", "SQLAgent")
        journal.step_finished("a", "SQLAgent")
        journal.finish_execution("a", status="done")
        journal.start_execution("b")
        journal.step_started("b", "SQLAgent")

        ra = journal.recover("a")
        rb = journal.recover("b")
        assert ra["status"] == "done"
        assert rb["status"] == "running"  # b 只有 started，租约未过期 → running
        assert rb["completed"] == []


class TestOrchestratorJournal:
    def test_orchestrator_writes_and_recovers(self, tmp_path, monkeypatch):
        from app.agent import journal as journal_mod
        from app.agent.orchestrator import MultiAgentOrchestrator

        j = ExecutionJournal(path=tmp_path / "j.jsonl", lease_seconds=60)
        monkeypatch.setattr(journal_mod, "execution_journal", j)
        monkeypatch.setenv("ANALYSIS_USE_LLM", "0")
        monkeypatch.setenv("REPORT_USE_LLM", "0")

        # SQLAgent 先走 _plan_and_compile（受控链路），这里直接 mock 掉让测试不碰 LLM
        with patch("app.agent.agents._plan_and_compile") as pnc, patch(
            "app.agent.agents.run_sql"
        ) as run:
            pnc.return_value = ("SELECT * FROM orders LIMIT 10", [], "x", {})
            run.return_value = ([{"id": 1}], ["id"])

            res = asyncio.run(MultiAgentOrchestrator().process("查询订单", actor="tester"))
            eid = res["execution_id"]
            assert eid

            report = j.recover(eid)
            assert report["status"] == "done"
            assert report["completed"] == ["SQLAgent", "AnalysisAgent", "ReportAgent"]
            assert report["resume_from"] is None

    def test_orchestrator_marks_needs_approval_in_journal(self, tmp_path, monkeypatch):
        from app.agent import journal as journal_mod
        from app.agent.orchestrator import MultiAgentOrchestrator

        j = ExecutionJournal(path=tmp_path / "j.jsonl", lease_seconds=60)
        monkeypatch.setattr(journal_mod, "execution_journal", j)
        monkeypatch.setenv("ANALYSIS_USE_LLM", "0")
        monkeypatch.setenv("REPORT_USE_LLM", "0")

        with patch("app.agent.agents._plan_and_compile") as pnc:
            # 无 LIMIT → assess_risk needs_approval → 审批中断
            pnc.return_value = ("SELECT * FROM orders", [], "x", {})

            res = asyncio.run(MultiAgentOrchestrator().process("查询订单", actor="tester"))
            eid = res["execution_id"]

            report = j.recover(eid)
            assert report["status"] == "needs_approval"
            assert {s["step"]: s["status"] for s in report["steps"]}["SQLAgent"] == "blocked"
