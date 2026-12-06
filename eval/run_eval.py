#!/usr/bin/env python3
"""项目内所有 Agent 的统一评测入口。

默认运行 NL2SQL gold/语义评测和固定输入的 Analysis/Report 评测；
真实模型链路必须通过 --live 显式启用。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from eval.core.registry import get_adapter, get_agent_spec, list_agents  # noqa: E402
from eval.core.runner import run_agent  # noqa: E402
from eval.nl2sql.metadata import collect_metadata  # noqa: E402
from eval.nl2sql.render_dashboard import render_dashboard as render_agent_dashboard  # noqa: E402
from eval.render_dashboard import render_dashboard  # noqa: E402

BASELINE = HERE / "baseline.json"
REPORTS = HERE / "reports"


def compare_metrics(agent: str, metrics: dict, baseline: dict, *, live: bool = False) -> dict:
    """按 Agent 比较下限和上限；启用门禁后，指标缺失不得放行。"""
    minimums = dict((baseline.get("thresholds") or {}).get(agent) or {})
    maximums = dict((baseline.get("max_thresholds") or {}).get(agent) or {})
    if live:
        minimums.update((baseline.get("live_thresholds") or {}).get(agent) or {})
        maximums.update((baseline.get("live_max_thresholds") or {}).get(agent) or {})

    comparisons = {}
    for key, threshold in minimums.items():
        value = metrics.get(key)
        passed = value is not None and float(value) >= float(threshold)
        comparisons[key] = {
            "value": value,
            "operator": ">=",
            "threshold": threshold,
            "passed": passed,
            "skipped": False,
        }
    for key, threshold in maximums.items():
        value = metrics.get(key)
        passed = value is not None and float(value) <= float(threshold)
        comparisons[key] = {
            "value": value,
            "operator": "<=",
            "threshold": threshold,
            "passed": passed,
            "skipped": False,
        }
    return {
        "enabled": bool(comparisons),
        "passed": bool(comparisons) and all(item["passed"] for item in comparisons.values()),
        "comparisons": comparisons,
    }


def _error_report(agent: str, spec: dict, error: str) -> dict:
    path = Path(spec["dataset"])
    return {
        "agent": agent,
        "mode": "error",
        "metrics": {},
        "dataset": {"name": agent, "version": "unknown", "cases": 0, "path": str(path)},
        "cases": [],
        "failure_counts": {"runner_error": 1},
        "error": error,
    }


def _run_nl2sql(output_dir: Path, repeat: int, live: bool, enforce: bool) -> dict:
    """委托既有专属入口，保留数值准确率和阶段准确率口径。"""
    json_out = output_dir / "nl2sql_semantic.json"
    html_out = output_dir / "nl2sql_semantic.html"
    command = [
        sys.executable,
        str(HERE / "nl2sql" / "run_eval.py"),
        "--repeat", str(repeat),
        "--json-out", str(json_out),
        "--html-out", str(html_out),
    ]
    if live:
        command.append("--with-llm")
    if enforce:
        command.append("--enforce")
    completed = subprocess.run(command, cwd=ROOT, check=False)
    if not json_out.exists():
        return _error_report(
            "nl2sql_semantic",
            get_agent_spec("nl2sql_semantic"),
            f"专属评测未生成报告，exit={completed.returncode}",
        )
    report = json.loads(json_out.read_text(encoding="utf-8"))
    report["agent"] = "nl2sql_semantic"
    report["process_returncode"] = completed.returncode
    return report


def _percentile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    values = sorted(values)
    index = min(len(values) - 1, max(0, int(round((len(values) - 1) * ratio))))
    return round(values[index], 2)


def aggregate_reports(reports: list[dict], skipped: list[dict], metadata: dict, *, live: bool) -> dict:
    case_records = [dict(case, agent=report["agent"]) for report in reports for case in report.get("cases", [])]
    runs = [run for case in case_records for run in case.get("runs", [])]
    case_passed = sum(1 for case in case_records if case.get("passed"))
    single_run_cases = [case for case in case_records if not case.get("runs")]
    execution_count = len(runs) + len(single_run_cases)
    execution_passed = (
        sum(1 for run in runs if run.get("passed"))
        + sum(1 for case in single_run_cases if case.get("passed"))
    )
    pass_rate = execution_passed / execution_count if execution_count else None

    latencies = [
        float(run.get("latency_ms", run.get("elapsed_ms", 0)) or 0)
        for run in runs
    ]
    failures: dict[str, int] = {}
    for report in reports:
        for name, count in (report.get("failure_counts") or {}).items():
            failures[name] = failures.get(name, 0) + count

    gates = {report["agent"]: report.get("gate") or {} for report in reports}
    gate_passed = bool(reports) and all(gate.get("passed") for gate in gates.values())
    return {
        "generated_at": metadata.get("generated_at"),
        "mode": "live" if live else "deterministic",
        "metadata": metadata,
        "registered_agents": list_agents(),
        "metrics": {
            "pass_rate": pass_rate,
            "case_pass_rate": case_passed / len(case_records) if case_records else None,
            "error_rate": (
                sum(1 for run in runs if run.get("failure_type") in {"runtime_error", "llm_error"}) / len(runs)
                if runs else None
            ),
            "latency_p50_ms": _percentile(latencies, 0.5),
            "latency_p95_ms": _percentile(latencies, 0.95),
        },
        "counts": {
            "agents_registered": len(list_agents()),
            "agents_executed": len(reports),
            "agents_skipped": len(skipped),
            "cases": sum((report.get("dataset") or {}).get("cases", 0) for report in reports),
            "evaluated_case_records": len(case_records),
            "runs": len(runs),
        },
        "gate": {"enabled": bool(reports), "passed": gate_passed, "agents": gates},
        "failure_counts": dict(sorted(failures.items())),
        "agents": reports,
        "skipped": skipped,
        "cases": case_records,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="全 Agent 统一评测中台")
    parser.add_argument(
        "--agent", dest="agents", action="append", choices=["all", *list_agents()],
        help="选择评测对象，可重复传入；默认 all",
    )
    parser.add_argument("--repeat", type=int, default=1, help="每条用例重复运行次数")
    parser.add_argument("--live", action="store_true", help="启用 Single/Multi/SQL 和 NL2SQL 真实模型链路")
    parser.add_argument("--baseline", default=str(BASELINE))
    parser.add_argument("--enforce", action="store_true", help="任一 Agent 门禁失败时返回非 0")
    parser.add_argument("--output-dir", default=str(REPORTS), help="JSON 和 HTML 报告目录")
    args = parser.parse_args()
    if args.repeat < 1:
        parser.error("--repeat 必须大于等于 1")

    baseline_path = Path(args.baseline)
    if not baseline_path.exists() and args.enforce:
        print(f"baseline 不存在: {baseline_path}", file=sys.stderr)
        return 2
    baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else {}
    selected = list_agents() if not args.agents or "all" in args.agents else list(dict.fromkeys(args.agents))
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    metadata = collect_metadata()

    reports = []
    skipped = []
    for agent in selected:
        spec = get_agent_spec(agent)
        if spec.get("llm") == "required_for_live" and not args.live:
            skipped.append({"agent": agent, "reason": "真实模型链路未启用，请显式添加 --live"})
            print(f"[SKIP] {agent}: 需要 --live")
            continue

        print("=" * 70)
        print(f"[RUN] {agent} · repeat={args.repeat} · live={args.live}")
        if spec.get("delegated"):
            report = _run_nl2sql(output_dir, args.repeat, args.live, args.enforce)
        else:
            try:
                report = run_agent(get_adapter(agent), Path(spec["dataset"]), repeat=args.repeat)
            except Exception as exc:  # noqa: BLE001 —— 单 Agent 失败不中断总评测
                report = _error_report(agent, spec, str(exc))
            report["mode"] = "live" if spec.get("llm") == "required_for_live" else "deterministic"
            report["generated_at"] = metadata["generated_at"]
            report["metadata"] = metadata
            report["dataset"]["sha256"] = hashlib.sha256(Path(spec["dataset"]).read_bytes()).hexdigest()

        gate = compare_metrics(agent, report.get("metrics") or {}, baseline, live=args.live)
        delegated_gate = report.get("gate") or {}
        if spec.get("delegated") and delegated_gate.get("enabled"):
            gate["passed"] = gate["passed"] and bool(delegated_gate.get("passed"))
            gate["delegated_passed"] = bool(delegated_gate.get("passed"))
        report["gate"] = gate
        reports.append(report)

        if not spec.get("delegated"):
            json_out = output_dir / f"{agent}.json"
            json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
            render_agent_dashboard(report, output_dir / f"{agent}.html")
        metrics = report.get("metrics") or {}
        primary_rate = metrics.get("pass_rate")
        if primary_rate is None:
            primary_rate = metrics.get("execution_accuracy" if args.live else "gold_pass_rate")
        print(
            f"[{'PASS' if gate['passed'] else 'FAIL'}] {agent}: "
            f"pass_rate={primary_rate}, "
            f"case_pass_rate={metrics.get('case_pass_rate')}, failures={report.get('failure_counts') or {}}"
        )

    # 只跑部分 Agent 时保留上一次其他 Agent 的报告，避免看板其他 Agent 变成 not_run。
    json_out = output_dir / "latest.json"
    previous_agents: list[dict] = []
    previous_skipped: list[dict] = []
    if json_out.exists():
        try:
            previous = json.loads(json_out.read_text(encoding="utf-8"))
            previous_agents = previous.get("agents") or []
            previous_skipped = previous.get("skipped") or []
        except (json.JSONDecodeError, OSError):
            pass
    current_agents = {report["agent"] for report in reports}
    merged_reports = [
        report for report in previous_agents if report.get("agent") not in current_agents
    ] + reports
    merged_skipped = [
        item for item in previous_skipped if item.get("agent") not in current_agents
    ] + skipped
    summary = aggregate_reports(merged_reports, merged_skipped, metadata, live=args.live)
    html_out = output_dir / "latest.html"
    json_out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    render_dashboard(summary, html_out)

    print("=" * 70)
    print(f"总门禁: {'PASS' if summary['gate']['passed'] else 'FAIL'}")
    print(f"总报告: {json_out}")
    print(f"总看板: {html_out}")
    if not reports:
        return 2
    return 1 if args.enforce and not summary["gate"]["passed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
