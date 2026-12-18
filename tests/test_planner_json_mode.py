"""结构化输出测试：确保规划器使用 response_format，并在服务端不支持时回退。"""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.config import settings
from app.nlsql.semantic import planner
from app.nlsql.semantic.types import Session

_DECISION = {
    "status": "query",
    "reason": "按 9 月统计成交额",
    "missing_fields": [],
    "plan": {
        "metric": "gmv",
        "start": "2026-09-01",
        "end": "2026-09-30",
        "dimensions": [],
        "city": None,
        "cities": None,
        "end_inclusive": True,
    },
    "tables": ["ads_order_day_metric"],
    "evidence": {
        "metric": [{"message": 0, "quote": "成交额"}],
        "date": [{"message": 0, "quote": "9月"}],
    },
}


class _FakeCompletions:
    def __init__(self, fail_first: bool = False, invalid_first: bool = False):
        self.fail_first = fail_first
        self.invalid_first = invalid_first
        self.calls: list[dict] = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail_first and len(self.calls) == 1:
            raise RuntimeError("response_format is not supported by this model")
        content = (
            "不是 JSON"
            if self.invalid_first and len(self.calls) == 1
            else json.dumps(_DECISION, ensure_ascii=False)
        )
        message = SimpleNamespace(content=content, tool_calls=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


def _client(completions):
    return SimpleNamespace(chat=SimpleNamespace(completions=completions))


def _session():
    return Session(id="p1", messages=["2026年9月成交额"])


def test_planner_uses_json_response_format(monkeypatch):
    completions = _FakeCompletions()
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_json_mode", True)
    monkeypatch.setattr(planner, "OpenAI", lambda **kwargs: _client(completions))

    decision = planner.interpret(_session())

    assert decision.plan.metric == "gmv"
    assert completions.calls[0]["response_format"] == {"type": "json_object"}


def test_planner_falls_back_when_json_mode_unsupported(monkeypatch):
    completions = _FakeCompletions(fail_first=True)
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_json_mode", True)
    monkeypatch.setattr(planner, "OpenAI", lambda **kwargs: _client(completions))

    decision = planner.interpret(_session())

    assert decision.plan.metric == "gmv"
    assert len(completions.calls) == 2
    assert "response_format" not in completions.calls[1]


def test_planner_retries_invalid_json(monkeypatch):
    completions = _FakeCompletions(invalid_first=True)
    monkeypatch.setattr(settings, "llm_api_key", "test-key")
    monkeypatch.setattr(settings, "llm_json_mode", True)
    monkeypatch.setattr(planner, "OpenAI", lambda **kwargs: _client(completions))

    decision = planner.interpret(_session())

    assert decision.plan.metric == "gmv"
    assert len(completions.calls) == 2
    assert completions.calls[1]["messages"][-1]["role"] == "user"
