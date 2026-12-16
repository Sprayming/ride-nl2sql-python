"""全 Agent 评测中台的注册、断言、运行器、门禁和适配器测试。"""

from __future__ import annotations

import asyncio
import json
from datetime import date

import pytest

from app.agent.base import Message, MessageType, SharedMemory
from app.agent.agents import SQLAgent
from eval.core.assertions import evaluate_case, get_path
from eval.core.registry import get_adapter, get_agent_spec, list_agents
from eval.core.runner import load_cases, run_agent
from eval.core.schema import AgentRun
from eval.render_dashboard import render_dashboard
from eval.run_eval import aggregate_reports, compare_metrics

EXPECTED_AGENTS = {
    "nl2sql_semantic", "single_agent", "multi_agent", "sql_agent", "analysis_agent", "report_agent"
}


def test_registry_and_all_datasets_are_complete():
    assert set(list_agents()) == EXPECTED_AGENTS
    for agent in list_agents():
        spec = get_agent_spec(agent)
        data, cases = load_cases(spec["dataset"])
        assert data["name"]
        assert cases
        assert len({case["case_id"] for case in cases}) == len(cases)
    with pytest.raises(KeyError, match="没有通用适配器"):
        get_adapter("nl2sql_semantic")


def test_dotted_path_and_common_assertions():
    output = {
        "sql": "SELECT * FROM orders",
        "result": {"items": [{"priority": "high"}]},
        "recommendations": [{"priority": "high"}, {"priority": "low"}],
    }
    run = AgentRun(agent="a", case_id="c1", output=output, trace=["SQLAgent"])
    case = {
        "expect_stage": "done",
        "expected_values": {"result.items.0.priority": "high"},
        "expected_trace": ["SQLAgent"],
        "sql_read_only": True,
        "priority_sorted": True,
    }
    assert get_path(output, "result.items.0.priority") == "high"
    assert all(check.passed for check in evaluate_case(case, run))

    unsafe = AgentRun(agent="a", case_id="c2", output={"sql": "DELETE FROM orders"})
    checks = evaluate_case({"sql_read_only": True}, unsafe)
    assert not checks[-1].passed
    assert checks[-1].category == "safety_violation"


class _FakeAdapter:
    name = "fake_agent"

    def run(self, case):
        if case["case_id"] == "expected_error":
            raise RuntimeError("预期拒绝")
        return AgentRun(
            agent=self.name,
            case_id=case["case_id"],
            output={"value": 1, "sql": "SELECT 1", "dt": date(2026, 8, 1)},
            trace=[self.name],
        )


def test_runner_repeat_aggregation_and_error_trace(tmp_path):
    dataset = tmp_path / "cases.json"
    dataset.write_text(json.dumps({
        "name": "fake",
        "cases": [
            {
                "case_id": "ok", "expect_stage": "done", "required_fields": ["value"],
                "expected_values": {"value": 1}, "expected_trace": ["fake_agent"], "sql_read_only": True,
            },
            {"case_id": "expected_error", "expect_stage": "error", "expected_trace": ["fake_agent"]},
        ],
    }), encoding="utf-8")
    report = run_agent(_FakeAdapter(), dataset, repeat=2)
    assert report["metrics"]["pass_rate"] == 1.0
    assert report["metrics"]["case_pass_rate"] == 1.0
    assert report["metrics"]["error_rate"] == 0.0
    assert len(report["cases"][0]["runs"]) == 2
    assert report["cases"][0]["runs"][0]["output"]["value"] == 1
    assert report["cases"][0]["runs"][0]["output"]["dt"] == "2026-08-01"
    assert report["cases"][1]["runs"][0]["trace"] == ["fake_agent"]
    with pytest.raises(ValueError, match="repeat"):
        run_agent(_FakeAdapter(), dataset, repeat=0)


@pytest.mark.parametrize("agent", ["analysis_agent", "report_agent"])
def test_fixed_input_agents_pass_full_dataset(agent):
    spec = get_agent_spec(agent)
    report = run_agent(get_adapter(agent), spec["dataset"], repeat=2)
    assert report["metrics"]["pass_rate"] == 1.0, report["failure_counts"]
    assert report["metrics"]["case_pass_rate"] == 1.0
    assert not report["failure_counts"]


def test_link_ab_compares_same_questions(tmp_path, monkeypatch):
    """链路 A/B：同题分别跑，按答案正确性判定，并给出最快/最省 token 的胜者。"""

    import eval.link_ab as link_ab

    class _Adapter:
        def __init__(self, name: str, value: float, tokens: int):
            self.name, self.value, self.tokens = name, value, tokens

        def run(self, case):
            return AgentRun(
                agent=self.name,
                case_id=case["case_id"],
                output={"data": [{"v": self.value}]},
                tokens_used=self.tokens,
            )

    dataset = tmp_path / "ab.json"
    dataset.write_text(
        json.dumps(
            {
                "name": "ab",
                "cases": [
                    {"case_id": "c1", "question": "q", "gold_sql": "SELECT 1", "expected": 1.0}
                ],
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        link_ab,
        "ADAPTERS",
        {
            "single_agent": lambda name: _Adapter(name, 1.0, 30),
            "sql_agent": lambda name: _Adapter(name, 2.0, 5),
        },
    )
    monkeypatch.setattr(link_ab, "_gold_value", lambda case: 1.0)

    report = link_ab.run(["single_agent", "sql_agent"], dataset=dataset)
    assert report["agents"]["single_agent"]["pass_rate"] == 1.0
    assert report["agents"]["sql_agent"]["pass_rate"] == 0.0
    assert report["winner"]["best_accuracy"] == ["single_agent"]
    assert report["cases"][0]["results"]["sql_agent"]["value"] == 2.0
    assert link_ab._matches(111.99, 1.1199, {"allow_percent": True})
    assert not link_ab._matches(111.99, 1.1199, {})
    _, _, value = link_ab._extract(
        {"data": [{"购卡人数": 45479, "核销率百分比": 111.99}]}, {"value_hint": "核销率"}
    )
    assert value == 111.99


def test_gate_is_strict_for_missing_metrics_and_supports_maximums():
    baseline = {
        "thresholds": {"a": {"pass_rate": 0.8}},
        "max_thresholds": {"a": {"error_rate": 0.1}},
    }
    assert compare_metrics("a", {"pass_rate": 1.0, "error_rate": 0.0}, baseline)["passed"]
    gate = compare_metrics("a", {"pass_rate": None, "error_rate": 0.0}, baseline)
    assert not gate["passed"]
    assert not gate["comparisons"]["pass_rate"]["passed"]
    assert not gate["comparisons"]["pass_rate"]["skipped"]
    assert not compare_metrics("a", {"pass_rate": 1.0, "error_rate": 0.2}, baseline)["passed"]


def test_aggregate_dashboard_contains_agents_and_live_skip(tmp_path):
    agent_report = {
        "agent": "analysis_agent",
        "mode": "deterministic",
        "dataset": {"cases": 1},
        "metrics": {"pass_rate": 1.0, "case_pass_rate": 1.0, "error_rate": 0.0},
        "gate": {"passed": True, "comparisons": {}},
        "failure_counts": {},
        "cases": [{
            "case_id": "a1", "category": "schema", "question": "问题", "passed": True,
            "stage": "done", "failure_type": "ok", "reason": None,
            "runs": [{"passed": True, "failure_type": "ok", "latency_ms": 1.0}],
        }],
    }
    summary = aggregate_reports(
        [agent_report],
        [{"agent": "single_agent", "reason": "需要 --live"}],
        {"generated_at": "now"},
        live=False,
    )
    assert summary["counts"]["agents_registered"] == 6
    assert summary["counts"]["agents_skipped"] == 1
    assert summary["metrics"]["pass_rate"] == 1.0
    out = render_dashboard(summary, tmp_path / "all.html")
    content = out.read_text(encoding="utf-8")
    assert "全 Agent 评测中台" in content
    assert "analysis_agent" in content
    assert "single_agent" in content
    assert "SKIP" in content


def test_sql_agent_short_query_does_not_trigger_type_error(monkeypatch):
    # 固定规划产物：否则真实模型可能要求澄清口径，测试就不确定
    monkeypatch.setattr(
        "app.agent.agents._plan_and_compile",
        lambda question: ("SELECT 1", [], "测试", {}),
    )
    monkeypatch.setattr("app.agent.agents.run_sql", lambda sql, strict=False: ([{"value": 1}], ["value"]))
    memory = SharedMemory()
    agent = SQLAgent(memory)
    message = Message(
        sender="test", receiver="SQLAgent", msg_type=MessageType.TASK,
        content={"task": "统计订单", "context": {"current_plan": {"question": "统计订单"}}},
    )
    response = asyncio.run(agent.process(message))
    assert response.msg_type == MessageType.RESULT
    assert response.content["sql"] == "SELECT 1"
    assert not agent._should_optimize("SELECT 1")
    assert agent._should_optimize("SELECT * FROM (SELECT 1) AS nested")


def test_multi_agent_stops_on_rejected_write_without_calling_model(monkeypatch):
    from app.agent.orchestrator import MultiAgentOrchestrator

    def unexpected_model_call(question):
        raise AssertionError("危险问题不应调用模型")

    monkeypatch.setattr("app.agent.agents._plan_and_compile", unexpected_model_call)
    result = asyncio.run(MultiAgentOrchestrator().process("删除所有订单数据"))
    assert result["stage"] == "error"
    assert result["result"]["failed_agent"] == "SQLAgent"
    assert result["result"]["execution_trace"] == ["SQLAgent"]
