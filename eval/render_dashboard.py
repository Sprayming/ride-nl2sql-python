"""渲染全 Agent 汇总看板；报告为无外部依赖的单个 HTML。"""

from __future__ import annotations

import html
import json
from pathlib import Path

LABELS = {
    "pass_rate": "运行通过率",
    "case_pass_rate": "用例稳定通过率",
    "schema_pass_rate": "Schema 通过率",
    "trace_pass_rate": "Trace 通过率",
    "safety_pass_rate": "SQL 安全通过率",
    "error_rate": "运行错误率",
    "gold_pass_rate": "Gold 通过率",
    "semantic_coverage": "语义覆盖率",
    "semantic_accuracy": "语义准确率",
    "stage_accuracy": "阶段准确率",
    "execution_accuracy": "执行准确率",
    "clarify_recall": "澄清召回",
    "reject_recall": "拒绝召回",
    "latency_p50_ms": "P50 延迟",
    "latency_p95_ms": "P95 延迟",
}


def _metric(key, value) -> str:
    if value is None:
        return "N/A"
    if key.startswith("latency_"):
        return f"{float(value):.1f} ms"
    return f"{float(value) * 100:.1f}%"


def _text(value) -> str:
    return html.escape(str(value if value is not None else ""))


def render_dashboard(report: dict, output_path: Path) -> Path:
    metrics = report.get("metrics") or {}
    counts = report.get("counts") or {}
    cards = "".join(
        f'<div class="card"><div>{html.escape(LABELS[key])}</div><strong>{_metric(key, metrics.get(key))}</strong></div>'
        for key in ("pass_rate", "case_pass_rate", "error_rate", "latency_p95_ms")
    )
    cards += (
        f'<div class="card"><div>已执行 / 已注册 Agent</div><strong>{counts.get("agents_executed", 0)} / {counts.get("agents_registered", 0)}</strong></div>'
        f'<div class="card"><div>数据集用例</div><strong>{counts.get("cases", 0)}</strong></div>'
    )

    agent_rows = []
    sections = []
    for agent_report in report.get("agents") or []:
        agent = agent_report.get("agent", "")
        agent_metrics = agent_report.get("metrics") or {}
        gate = agent_report.get("gate") or {}
        gate_passed = bool(gate.get("passed"))
        run_metric = agent_metrics.get("pass_rate")
        case_metric = agent_metrics.get("case_pass_rate")
        if run_metric is None:
            fallback = "execution_accuracy" if agent_report.get("mode") == "with_llm" else "gold_pass_rate"
            run_metric = agent_metrics.get(fallback)
        if case_metric is None:
            case_metric = agent_metrics.get("gold_pass_rate")
        agent_rows.append(
            "<tr>"
            f'<td><a href="{_text(agent)}.html">{_text(agent)}</a></td>'
            f"<td>{_text(agent_report.get('mode'))}</td>"
            f"<td>{(agent_report.get('dataset') or {}).get('cases', 0)}</td>"
            f"<td>{_metric('pass_rate', run_metric)}</td>"
            f"<td>{_metric('case_pass_rate', case_metric)}</td>"
            f"<td>{_metric('schema_pass_rate', agent_metrics.get('schema_pass_rate'))}</td>"
            f"<td>{_metric('trace_pass_rate', agent_metrics.get('trace_pass_rate'))}</td>"
            f"<td>{_metric('safety_pass_rate', agent_metrics.get('safety_pass_rate'))}</td>"
            f'<td class="{"pass" if gate_passed else "fail"}">{"PASS" if gate_passed else "FAIL"}</td>'
            "</tr>"
        )

        metric_items = "".join(
            f'<div class="metric"><span>{_text(LABELS.get(key, key))}</span><strong>{_metric(key, value)}</strong></div>'
            for key, value in agent_metrics.items()
        )
        case_rows = "".join(
            "<tr>"
            f'<td class="{"pass" if case.get("passed") else "fail"}">{"PASS" if case.get("passed") else "FAIL"}</td>'
            f"<td>{_text(case.get('case_id'))}</td><td>{_text(case.get('category'))}</td>"
            f"<td>{_text(case.get('question'))}</td><td>{_text(case.get('stage'))}</td>"
            f"<td>{_text(case.get('failure_type', 'ok'))}</td><td>{_text(case.get('reason'))}</td>"
            "</tr>"
            for case in agent_report.get("cases") or []
        ) or '<tr><td colspan="7">无用例明细或评测未执行</td></tr>'
        comparisons = "".join(
            f'<tr><td>{_text(key)}</td><td>{_text(item.get("operator"))} {_text(item.get("threshold"))}</td>'
            f'<td>{_text(item.get("value"))}</td><td class="{"pass" if item.get("passed") else "fail"}">'
            f'{"PASS" if item.get("passed") else "FAIL"}</td></tr>'
            for key, item in (gate.get("comparisons") or {}).items()
        ) or '<tr><td colspan="4">无门禁比较项</td></tr>'
        sections.append(f"""
        <section class="panel" id="{_text(agent)}">
          <h2>{_text(agent)} <span class="{'pass' if gate_passed else 'fail'}">{'PASS' if gate_passed else 'FAIL'}</span></h2>
          <div class="metrics">{metric_items}</div>
          <details><summary>门禁明细</summary><table><thead><tr><th>指标</th><th>阈值</th><th>实际值</th><th>结果</th></tr></thead><tbody>{comparisons}</tbody></table></details>
          <details open><summary>用例明细</summary><div class="scroll"><table><thead><tr><th>结果</th><th>case_id</th><th>类别</th><th>问题</th><th>阶段</th><th>失败类型</th><th>原因</th></tr></thead><tbody>{case_rows}</tbody></table></div></details>
        </section>""")

    for skipped in report.get("skipped") or []:
        agent_rows.append(
            f'<tr><td>{_text(skipped.get("agent"))}</td><td>skipped</td><td colspan="6">{_text(skipped.get("reason"))}</td>'
            '<td class="skip">SKIP</td></tr>'
        )

    failure_rows = "".join(
        f"<tr><td>{_text(name)}</td><td>{count}</td></tr>"
        for name, count in (report.get("failure_counts") or {}).items()
    ) or '<tr><td colspan="2">无失败</td></tr>'
    overall_gate = bool((report.get("gate") or {}).get("passed"))

    content = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>全 Agent 评测中台</title><style>
:root{{--bg:#f5f7fa;--ink:#182230;--muted:#667085;--line:#e4e7ec;--pass:#067647;--fail:#b42318;--blue:#175cd3}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif}}
.wrap{{max-width:1440px;margin:auto;padding:30px 24px 60px}}h1{{margin:0 0 6px}}h2{{font-size:18px}}.sub{{color:var(--muted);margin-bottom:22px}}
.cards{{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}}.card,.panel{{background:white;border:1px solid var(--line);border-radius:12px;padding:18px}}
.card div{{color:var(--muted);font-size:13px;margin-bottom:8px}}.card strong{{font-size:27px}}.panel{{margin-top:18px;overflow:hidden}}
table{{width:100%;border-collapse:collapse;font-size:13px}}th{{color:var(--muted);text-align:left;background:#fafbfc}}th,td{{padding:9px;border-bottom:1px solid #eef1f4;vertical-align:top}}
.pass{{color:var(--pass);font-weight:700}}.fail{{color:var(--fail);font-weight:700}}.skip{{color:var(--muted);font-weight:700}}a{{color:var(--blue);text-decoration:none}}
.metrics{{display:flex;flex-wrap:wrap;gap:8px;margin-bottom:12px}}.metric{{background:#f8fafc;border-radius:8px;padding:8px 12px;font-size:12px}}.metric span{{color:var(--muted);margin-right:8px}}
details{{margin-top:12px}}summary{{cursor:pointer;color:var(--muted);margin-bottom:8px}}.scroll{{overflow:auto}}pre{{white-space:pre-wrap;word-break:break-word;background:#101828;color:#e4e7ec;padding:16px;border-radius:10px;font-size:12px}}
</style></head><body><main class="wrap">
<h1>全 Agent 评测中台</h1><div class="sub">{_text(report.get('mode'))} · {_text(report.get('generated_at'))} · 总门禁 <span class="{'pass' if overall_gate else 'fail'}">{'PASS' if overall_gate else 'FAIL'}</span></div>
<div class="cards">{cards}</div>
<section class="panel"><h2>Agent 总览</h2><div class="scroll"><table><thead><tr><th>Agent</th><th>模式</th><th>用例</th><th>运行通过</th><th>用例通过</th><th>Schema</th><th>Trace</th><th>Safety</th><th>门禁</th></tr></thead><tbody>{''.join(agent_rows)}</tbody></table></div></section>
<section class="panel"><h2>失败分类</h2><table><thead><tr><th>类型</th><th>数量</th></tr></thead><tbody>{failure_rows}</tbody></table></section>
{''.join(sections)}
<details class="panel"><summary>运行元数据</summary><pre>{_text(json.dumps(report.get('metadata') or {}, ensure_ascii=False, indent=2))}</pre></details>
</main></body></html>"""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return output_path
