#!/usr/bin/env python3
"""链路 A/B：同一组问题对比 single / multi / sql 三条链路。

与各 Agent 独立数据集的区别：这里所有链路吃同一批问题、同一份 gold SQL，
只比较可比的三个指标——答案是否正确、端到端延迟、token 成本。

用法（在 ride-nl2sql-python 目录下）：
    .venv/bin/python eval/link_ab.py
    .venv/bin/python eval/link_ab.py --agents single_agent,sql_agent --repeat 2
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval.core.adapters import MultiAgentAdapter, SingleAgentAdapter, SQLAgentAdapter  # noqa: E402
from eval.core.schema import AgentRun  # noqa: E402

DATASET = ROOT / "eval" / "datasets" / "link_ab.json"
REPORTS = ROOT / "eval" / "reports"
ALL_AGENTS = ("single_agent", "multi_agent", "sql_agent")
ADAPTERS = {
    "single_agent": SingleAgentAdapter,
    "multi_agent": MultiAgentAdapter,
    "sql_agent": SQLAgentAdapter,
}


def _percentile(values: list[float], ratio: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * ratio))))
    return round(ordered[index], 2)


def _gold_value(case: dict) -> float:
    """优先按 gold SQL 现算，失败再退回数据集里的 expected。"""

    try:
        from app.db.connection import execute_warehouse_sql

        rows, _ = execute_warehouse_sql(case["gold_sql"], max_rows=2)
        return float(rows[0][0])
    except Exception:  # noqa: BLE001 —— 数仓不可用时用冻结期望值兜底
        return float(case["expected"])


def _extract(output: dict, case: dict) -> tuple[str, list, float | None]:
    """兼容三条链路的输出结构，并按列名提示挑出要比较的指标列。

    single/sql 可能同时返回人数与比率多列，不能只取第一个数值。
    """

    result = output.get("result") if isinstance(output.get("result"), dict) else output
    sql = str(result.get("sql") or "")
    data = result.get("data") or []
    value = None
    if data and isinstance(data[0], dict):
        row = data[0]
        hint = case.get("value_hint")
        candidates = [
            (key, item)
            for key, item in row.items()
            if isinstance(item, (int, float)) and not isinstance(item, bool)
        ]
        if hint:
            candidates = [item for item in candidates if hint in str(item[0])] or candidates
        if candidates:
            value = float(candidates[0][1])
    return sql, data, value


def _matches(actual: float | None, expected: float, case: dict) -> bool:
    if actual is None:
        return False
    if math.isclose(actual, expected, rel_tol=1e-6, abs_tol=0.02):
        return True
    # 比率题允许百分比表示：1.1199 与 111.99% 视为同一口径。
    if case.get("allow_percent") and math.isclose(
        actual / 100, expected, rel_tol=1e-6, abs_tol=2e-4
    ):
        return True
    return False


def _run_case(adapter, case: dict, expected: float, repeat: int) -> dict:
    runs = []
    for _ in range(repeat):
        started = time.perf_counter()
        try:
            run: AgentRun = adapter.run(case)
        except Exception as exc:  # noqa: BLE001 —— 单次失败也是 A/B 结果
            run = AgentRun(agent=adapter.name, case_id=case["case_id"], stage="error", error=str(exc))
        latency = run.latency_ms or round((time.perf_counter() - started) * 1000, 2)
        sql, data, value = _extract(run.output or {}, case)
        passed = run.error is None and run.stage == "done" and _matches(value, expected, case)
        runs.append(
            {
                "passed": passed,
                "stage": run.stage,
                "error": run.error,
                "latency_ms": round(float(latency), 2),
                "tokens_used": int(run.tokens_used or 0),
                "value": value,
                "rows": len(data),
                "sql": sql[:500],
                "steps": run.steps,
            }
        )
    last = runs[-1]
    return {
        "passed": all(run["passed"] for run in runs),
        "pass_rate": sum(1 for run in runs if run["passed"]) / len(runs),
        "latency_ms": round(statistics.mean(run["latency_ms"] for run in runs), 2),
        "tokens_used": int(statistics.mean(run["tokens_used"] for run in runs)),
        "value": last["value"],
        "stage": last["stage"],
        "error": last["error"],
        "sql": last["sql"],
        "runs": runs,
    }


def _agent_metrics(results: dict[str, dict]) -> dict:
    latencies = [item["latency_ms"] for item in results.values()]
    tokens = [item["tokens_used"] for item in results.values()]
    passed = [item for item in results.values() if item["passed"]]
    return {
        "cases": len(results),
        "passed": len(passed),
        "pass_rate": len(passed) / len(results) if results else None,
        "avg_latency_ms": round(statistics.mean(latencies), 2) if latencies else None,
        "p50_latency_ms": _percentile(latencies, 0.5),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "avg_tokens": round(statistics.mean(tokens), 1) if tokens else None,
        "total_tokens": sum(tokens),
    }


def run(agents: list[str], repeat: int = 1, dataset: Path = DATASET) -> dict:
    data = json.loads(dataset.read_text(encoding="utf-8"))
    cases = data.get("cases") or []
    if not cases:
        raise ValueError(f"{dataset} 没有 cases")

    records = []
    for case in cases:
        expected = _gold_value(case)
        results = {
            name: _run_case(ADAPTERS[name](name), case, expected, repeat)
            for name in agents
        }
        records.append(
            {
                "case_id": case["case_id"],
                "question": case["question"],
                "expected": expected,
                "results": results,
            }
        )

    metrics = {
        name: _agent_metrics({record["case_id"]: record["results"][name] for record in records})
        for name in agents
    }
    best_rate = max((item["pass_rate"] or 0) for item in metrics.values())
    best = [name for name, item in metrics.items() if (item["pass_rate"] or 0) == best_rate]
    fastest = min(best, key=lambda name: metrics[name]["avg_latency_ms"] or float("inf"))
    cheapest = min(best, key=lambda name: metrics[name]["avg_tokens"] or float("inf"))

    return {
        "run_id": uuid.uuid4().hex,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "dataset": {
            "name": data.get("name", "link_ab"),
            "version": data.get("version", "v1"),
            "cases": len(cases),
            "path": str(dataset),
        },
        "repeat": repeat,
        "agents": metrics,
        "winner": {
            "best_pass_rate": best_rate,
            "best_accuracy": best,
            "fastest": fastest,
            "cheapest": cheapest,
        },
        "cases": records,
    }


def _render_html(report: dict) -> str:
    esc = lambda value: str(value).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    agents = list(report["agents"])

    def cell(result: dict) -> str:
        mark = "✓" if result["passed"] else "✗"
        color = "#3ddc97" if result["passed"] else "#ff6b6b"
        return (
            f"<td><span style='color:{color}'>{mark}</span> "
            f"{result['latency_ms']:.0f}ms / {result['tokens_used']} tok"
            f"<div class='muted'>{esc(result['value'] if result['value'] is not None else result['error'] or '')}</div></td>"
        )

    kpis = "".join(
        f"<div class='kpi'><div class='v'>{item['pass_rate']:.0%}</div>"
        f"<div class='k'>{esc(name)} · {item['avg_latency_ms']:.0f}ms · {item['avg_tokens']:.0f} tok</div></div>"
        for name, item in report["agents"].items()
    )
    rows = "".join(
        f"<tr><td class='mono'>{esc(case['case_id'])}</td><td>{esc(case['question'])}</td>"
        f"<td class='mono'>{esc(case['expected'])}</td>"
        + "".join(cell(case["results"][name]) for name in agents)
        + "</tr>"
        for case in report["cases"]
    )
    header = "".join(f"<th>{esc(name)}</th>" for name in agents)
    winner = report["winner"]
    summary = (
        f"准确率最高：{' / '.join(winner['best_accuracy'])}（{winner['best_pass_rate']:.0%}）；"
        f"其中最快：{winner['fastest']}；token 最省：{winner['cheapest']}。"
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>链路 A/B</title>
<style>
body{{margin:0;background:#0b0f14;color:#e6edf3;font:14px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}}
main{{max-width:1100px;margin:0 auto;padding:28px 20px 60px}}
h1{{font-size:24px;margin:0 0 6px}} .sub{{color:#8b98a9;font-size:13px;margin-bottom:20px}}
.kpis{{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:18px}}
.kpi{{background:#121820;border:1px solid #243040;border-radius:10px;padding:14px 18px;min-width:220px}}
.kpi .v{{font-size:22px;font-weight:700;color:#3ddc97}} .kpi .k{{color:#8b98a9;font-size:12px}}
table{{width:100%;border-collapse:collapse;background:#121820;border:1px solid #243040;border-radius:10px}}
th,td{{text-align:left;padding:9px 10px;border-bottom:1px solid #243040;font-size:12px;vertical-align:top}}
th{{color:#8b98a9;font-weight:500}} .mono{{font-family:ui-monospace,Menlo,monospace}}
.muted{{color:#8b98a9;font-size:11px}} .hint{{color:#8b98a9;font-size:13px}}
</style></head><body><main>
<h1>链路 A/B · single / multi / sql</h1>
<div class="sub">run {esc(report['run_id'][:8])} · {esc(report['dataset']['cases'])} 条同题 · 生成于 {esc(report['generated_at'])}</div>
<div class="kpis">{kpis}</div>
<p class="hint">{esc(summary)}</p>
<table><thead><tr><th>用例</th><th>问题</th><th>期望</th>{header}</tr></thead><tbody>{rows}</tbody></table>
</main></body></html>"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="链路 A/B 对比")
    parser.add_argument("--agents", default=",".join(ALL_AGENTS))
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--json-out", default=str(REPORTS / "link_ab.json"))
    parser.add_argument("--html-out", default=str(REPORTS / "link_ab.html"))
    args = parser.parse_args(argv)

    agents = [item.strip() for item in args.agents.split(",") if item.strip()]
    unknown = [name for name in agents if name not in ADAPTERS]
    if unknown:
        parser.error(f"未知 Agent: {unknown}")
    if args.repeat < 1:
        parser.error("--repeat 必须大于等于 1")

    report = run(agents, repeat=args.repeat)
    REPORTS.mkdir(parents=True, exist_ok=True)

    json_out = Path(args.json_out)
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    Path(args.html_out).write_text(_render_html(report), encoding="utf-8")

    for name, item in report["agents"].items():
        print(
            f"{name}: pass_rate={item['pass_rate']:.2f} "
            f"avg_latency={item['avg_latency_ms']}ms avg_tokens={item['avg_tokens']}"
        )
    winner = report["winner"]
    print(
        f"准确率最高: {winner['best_accuracy']} ({winner['best_pass_rate']:.0%}) | "
        f"最快: {winner['fastest']} | 最省 token: {winner['cheapest']}"
    )
    print(f"报告: {json_out} / {args.html_out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
