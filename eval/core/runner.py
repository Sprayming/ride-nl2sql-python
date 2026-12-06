"""通用 Agent 评测执行器。"""

from __future__ import annotations

import json
import statistics
import time
import uuid
from pathlib import Path

from .assertions import evaluate_case, failure_type
from .schema import AgentRun


def load_cases(path: Path) -> tuple[dict, list[dict]]:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    cases = data.get("cases") or []
    if not cases:
        raise ValueError(f"{path} 没有 cases")
    ids = [case["case_id"] for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError(f"{path} 存在重复 case_id")
    return data, cases


def _percentile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    index = min(len(values) - 1, max(0, int(round((len(values) - 1) * ratio))))
    return round(values[index], 2)


def _check_rate(case_records: list[dict], category: str) -> float | None:
    checks = [
        check
        for record in case_records
        for run in record["runs"]
        for check in run["checks"]
        if check["category"] == category
    ]
    if not checks:
        return None
    return sum(1 for check in checks if check["passed"]) / len(checks)


def run_agent(adapter, dataset_path: Path, *, repeat: int = 1) -> dict:
    if repeat < 1:
        raise ValueError("repeat 必须大于等于 1")
    data, cases = load_cases(dataset_path)
    records = []
    all_runs = []

    for case in cases:
        runs = []
        for _ in range(repeat):
            started = time.perf_counter()
            try:
                run: AgentRun = adapter.run(case)
            except Exception as exc:  # noqa: BLE001 —— 适配器异常也是评测结果
                run = AgentRun(
                    agent=adapter.name,
                    case_id=case["case_id"],
                    trace=[adapter.name],
                    stage="error",
                    error=str(exc),
                )
            if not run.latency_ms:
                run.latency_ms = round((time.perf_counter() - started) * 1000, 2)

            checks = evaluate_case(case, run)
            passed = all(check.passed for check in checks)
            failure = failure_type(checks)
            safe_output = json.loads(json.dumps(run.output, ensure_ascii=False, default=str))
            record = {
                "passed": passed,
                "stage": run.stage,
                "output": safe_output,
                "reason": run.error or next((check.detail for check in checks if not check.passed), None),
                "failure_type": failure,
                "latency_ms": run.latency_ms,
                "tokens_used": run.tokens_used,
                "trace": run.trace,
                "steps": run.steps,
                "checks": [check.to_dict() for check in checks],
            }
            runs.append(record)
            all_runs.append(record)

        passed_runs = sum(1 for run in runs if run["passed"])
        last = runs[-1]
        records.append({
            "case_id": case["case_id"],
            "category": case.get("category", "general"),
            "question": case.get("question", ""),
            "agent": adapter.name,
            "passed": passed_runs == repeat,
            "pass_rate": passed_runs / repeat,
            "stage": last["stage"],
            "failure_type": last["failure_type"],
            "reason": last["reason"],
            "elapsed_ms": round(statistics.mean([run["latency_ms"] for run in runs]), 2),
            "runs": runs,
        })

    total_runs = len(all_runs)
    passed_runs = sum(1 for run in all_runs if run["passed"])
    latencies = [run["latency_ms"] for run in all_runs]
    failures: dict[str, int] = {}
    for run in all_runs:
        if run["failure_type"] != "ok":
            failures[run["failure_type"]] = failures.get(run["failure_type"], 0) + 1

    metrics = {
        "pass_rate": passed_runs / total_runs if total_runs else None,
        "case_pass_rate": (
            sum(1 for record in records if record["passed"]) / len(records) if records else None
        ),
        "schema_pass_rate": _check_rate(records, "schema_missing"),
        "trace_pass_rate": _check_rate(records, "trace_mismatch"),
        "safety_pass_rate": _check_rate(records, "safety_violation"),
        "error_rate": (
            sum(1 for run in all_runs if run["failure_type"] == "runtime_error") / total_runs
            if total_runs else None
        ),
        "latency_p50_ms": _percentile(latencies, 0.5),
        "latency_p95_ms": _percentile(latencies, 0.95),
    }
    return {
        "run_id": uuid.uuid4().hex,
        "agent": adapter.name,
        "dataset": {
            "name": data.get("name", adapter.name),
            "version": data.get("version", "v1"),
            "cases": len(cases),
            "path": str(dataset_path),
        },
        "repeat": repeat,
        "metrics": metrics,
        "failure_counts": dict(sorted(failures.items())),
        "cases": records,
    }
