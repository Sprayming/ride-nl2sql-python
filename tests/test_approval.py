"""多 Agent 审批闸 + 计划冻结的测试。

覆盖三层：
1. assess_risk 纯函数风险判定
2. sql_fingerprint / ApprovalStore 指纹与冻结存储
3. 端到端：经 Orchestrator → SQLAgent 的审批闸（mock _plan_and_compile / run_sql，
   关掉 LLM 开关走模板兜底，保证不打网络、结果确定）
"""

import asyncio
import time
from unittest.mock import patch

import pytest

from app.agent.approval import (
    ApprovalStore,
    assess_risk,
    sql_fingerprint,
)
from app.agent.orchestrator import MultiAgentOrchestrator


class TestAssessRisk:
    def test_empty_sql_rejected(self):
        v = assess_risk("")
        assert v.decision == "rejected"
        assert v.reason == "empty_sql"

    def test_select_with_limit_allowed(self):
        v = assess_risk("SELECT * FROM orders LIMIT 10")
        assert v.decision == "allow"

    def test_select_without_limit_needs_approval(self):
        v = assess_risk("SELECT * FROM orders")
        assert v.decision == "needs_approval"
        assert v.reason == "no_limit"

    def test_join_needs_approval(self):
        v = assess_risk(
            "SELECT * FROM orders o JOIN users u ON o.user_id = u.id LIMIT 10"
        )
        assert v.decision == "needs_approval"
        assert v.reason == "multi_table_join"

    def test_write_rejected(self):
        v = assess_risk("DELETE FROM orders WHERE id = 1")
        assert v.decision == "rejected"
        assert v.reason == "write_not_allowed"

    def test_aggregation_with_limit_allowed(self):
        v = assess_risk("SELECT city, COUNT(*) FROM orders GROUP BY city LIMIT 20")
        assert v.decision == "allow"

    def test_constant_query_without_limit_allowed(self):
        # 不引用真实表的常量查询没有扫描风险，即使无 LIMIT 也放行
        v = assess_risk("SELECT 1")
        assert v.decision == "allow"
        assert v.reason == "constant_query"
        assert assess_risk("SELECT 1 + 1 AS x").decision == "allow"


class TestFingerprint:
    def test_deterministic(self):
        assert sql_fingerprint("SELECT * FROM t LIMIT 1") == sql_fingerprint(
            "SELECT * FROM t LIMIT 1"
        )

    def test_whitespace_normalized(self):
        assert sql_fingerprint("SELECT  *\nFROM t\nLIMIT 1") == sql_fingerprint(
            "SELECT * FROM t LIMIT 1"
        )

    def test_different_sql_different_fp(self):
        assert sql_fingerprint("SELECT * FROM t LIMIT 1") != sql_fingerprint(
            "SELECT * FROM t LIMIT 2"
        )


class TestApprovalStore:
    def test_freeze_fetch_verify_consume(self):
        store = ApprovalStore(ttl=60)
        fp = store.freeze("q", "SELECT * FROM orders LIMIT 10", "exp", "no_limit")
        assert fp
        assert store.fetch(fp) is not None
        assert store.verify(fp) is True
        assert store.verify("deadbeef") is False
        store.consume(fp)
        assert store.fetch(fp) is None
        assert store.verify(fp) is False

    def test_expiry(self):
        store = ApprovalStore(ttl=1)
        fp = store.freeze("q", "SELECT * FROM t LIMIT 1")
        assert store.verify(fp) is True
        time.sleep(1.2)
        assert store.fetch(fp) is None
        assert store.verify(fp) is False


@pytest.fixture
def no_llm(monkeypatch):
    """关掉分析/报告 Agent 的 LLM 开关，强制走模板兜底，避免打网络。"""
    monkeypatch.setenv("ANALYSIS_USE_LLM", "0")
    monkeypatch.setenv("REPORT_USE_LLM", "0")


class TestApprovalFlow:
    @staticmethod
    def _orch():
        return MultiAgentOrchestrator()

    def test_needs_approval_then_confirm_executes(self, no_llm):
        orch = self._orch()
        with patch("app.agent.agents._plan_and_compile") as pnc, patch(
            "app.agent.agents.run_sql"
        ) as run:
            pnc.return_value = ("SELECT * FROM orders", [], "全表订单", {})  # 无 LIMIT → 需审批
            run.return_value = ([{"id": 1}], ["id"])

            # 首次：返回待确认，且**未确认前不查库**
            first = asyncio.run(orch.process("查询订单", actor="tester"))
            assert first["stage"] == "needs_approval"
            fp = first["result"]["fingerprint"]
            assert fp
            assert first["result"]["approval_reason"] == "no_limit"
            run.assert_not_called()

            # 确认：凭指纹执行冻结计划
            second = asyncio.run(
                orch.process("查询订单", confirm=fp, actor="tester")
            )
            assert second["stage"] == "done"
            assert run.call_count == 1
            # 执行的是冻结的 SQL，与展示给用户的一致
            assert run.call_args[0][0] == "SELECT * FROM orders"

    def test_wrong_fingerprint_rejected(self, no_llm):
        orch = self._orch()
        with patch("app.agent.agents._plan_and_compile") as pnc, patch(
            "app.agent.agents.run_sql"
        ) as run:
            pnc.return_value = ("SELECT * FROM orders", [], "x", {})
            run.return_value = ([], [])
            # 未先冻结，直接伪造指纹确认 → 拒绝且不查库
            res = asyncio.run(
                orch.process("查询订单", confirm="0" * 64, actor="tester")
            )
            assert res["stage"] == "error"
            run.assert_not_called()

    def test_low_risk_executes_without_confirm(self, no_llm):
        orch = self._orch()
        with patch("app.agent.agents._plan_and_compile") as pnc, patch(
            "app.agent.agents.run_sql"
        ) as run:
            pnc.return_value = ("SELECT * FROM orders LIMIT 10", [], "x", {})  # 带 LIMIT → 放行
            run.return_value = ([{"id": 1}], ["id"])
            res = asyncio.run(orch.process("查询订单", actor="tester"))
            assert res["stage"] == "done"
            assert run.call_count == 1

    def test_write_sql_rejected_in_analysis_flow(self, no_llm):
        orch = self._orch()
        with patch("app.agent.agents._plan_and_compile") as pnc, patch(
            "app.agent.agents.run_sql"
        ) as run:
            # 问题本身通过校验，但计划编译出了写操作 → 审批闸拒绝，不查库
            pnc.return_value = ("DELETE FROM orders WHERE id=1", [], "x", {})
            run.return_value = ([], [])
            res = asyncio.run(orch.process("查询订单数据", actor="tester"))
            assert res["stage"] == "error"
            run.assert_not_called()
