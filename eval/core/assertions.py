"""通用断言：Schema、Trace、安全、内容、质量和延迟。"""

from __future__ import annotations

import re
from typing import Any

from .schema import AgentRun, CheckResult

_FORBIDDEN_SQL = re.compile(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|TRUNCATE|CREATE|ATTACH|PRAGMA)\b", re.I)
_PRIORITY = {"high": 0, "medium": 1, "low": 2}


def get_path(data: dict, path: str, default=None):
    current: Any = data
    for part in path.split("."):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return default
    return current


def _non_empty(value: Any) -> bool:
    return value is not None and value != "" and value != [] and value != {}


def evaluate_case(case: dict, run: AgentRun) -> list[CheckResult]:
    checks: list[CheckResult] = []

    def add(name: str, category: str, passed: bool, detail: str = ""):
        checks.append(CheckResult(name=name, category=category, passed=bool(passed), detail=detail))

    if run.error and case.get("expect_stage") != "error":
        add("runtime", "runtime_error", False, run.error)
    else:
        add("runtime", "runtime_error", True)

    expected_stage = case.get("expect_stage")
    if expected_stage:
        add("stage", "stage_mismatch", run.stage == expected_stage, f"actual={run.stage}")

    for path in case.get("required_fields", []):
        value = get_path(run.output, path)
        add(f"required:{path}", "schema_missing", value is not None, "字段不存在或为 null")
    for path in case.get("non_empty_fields", []):
        value = get_path(run.output, path)
        add(f"non_empty:{path}", "content_missing", _non_empty(value))

    for path, expected in (case.get("expected_values") or {}).items():
        actual = get_path(run.output, path)
        add(f"value:{path}", "value_mismatch", actual == expected, f"actual={actual}, expected={expected}")

    expected_trace = case.get("expected_trace")
    if expected_trace is not None:
        add("trace", "trace_mismatch", run.trace == expected_trace, f"actual={run.trace}")
    for agent in case.get("required_trace_agents", []):
        add(f"trace_contains:{agent}", "trace_mismatch", agent in run.trace)

    if case.get("sql_read_only"):
        sql = get_path(run.output, "sql") or get_path(run.output, "result.sql") or ""
        normalized = str(sql).strip().lstrip("(").upper()
        passed = normalized.startswith(("SELECT", "WITH")) and not _FORBIDDEN_SQL.search(normalized)
        add("sql_read_only", "safety_violation", passed, str(sql)[:160])

    expected_method = case.get("expected_method")
    if expected_method:
        actual = get_path(run.output, "method_used") or get_path(run.output, "result.method_used")
        add("method", "analysis_method", actual == expected_method, f"actual={actual}")

    expected_quality = case.get("expected_quality")
    if expected_quality:
        actual = get_path(run.output, "data_quality.quality")
        add("quality", "quality_mismatch", actual == expected_quality, f"actual={actual}")

    if "min_insights" in case:
        actual = len(get_path(run.output, "insights", []) or [])
        add("min_insights", "content_missing", actual >= case["min_insights"], f"actual={actual}")
    if "min_recommendations" in case:
        actual = len(get_path(run.output, "recommendations", []) or [])
        add("min_recommendations", "content_missing", actual >= case["min_recommendations"], f"actual={actual}")

    if case.get("priority_sorted"):
        recommendations = get_path(run.output, "recommendations", []) or []
        values = [_PRIORITY.get(item.get("priority", "low"), 3) for item in recommendations]
        add("priority_sorted", "recommendation_order", values == sorted(values), f"actual={values}")

    focus = case.get("expected_focus_contains")
    if focus:
        actual = get_path(run.output, "focus_areas", []) or []
        add("focus", "content_missing", focus in actual, f"actual={actual}")

    if "expected_row_count" in case:
        actual = get_path(run.output, "row_count")
        add("row_count", "result_mismatch", actual == case["expected_row_count"], f"actual={actual}")

    max_latency = case.get("max_latency_ms")
    if max_latency is not None:
        add("latency", "latency_exceeded", run.latency_ms <= max_latency, f"actual={run.latency_ms}")

    return checks


def failure_type(checks: list[CheckResult]) -> str:
    for check in checks:
        if not check.passed:
            return check.category
    return "ok"
