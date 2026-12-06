"""把评测 JSON 渲染成自包含 HTML 看板。"""

from __future__ import annotations

import html
import json
from pathlib import Path

METRIC_LABELS = {
    "gold_pass_rate": "Gold 通过率",
    "semantic_coverage": "语义覆盖率",
    "semantic_accuracy": "语义准确率",
    "stage_accuracy": "阶段准确率",
    "execution_accuracy": "执行准确率",
    "clarify_recall": "澄清召回",
    "reject_recall": "拒绝召回",
    "case_pass_rate": "用例稳定通过率",
    "e2e_pass_rate": "E2E 通过率",
    "pass_rate": "运行通过率",
    "schema_pass_rate": "Schema 通过率",
    "trace_pass_rate": "Trace 通过率",
    "safety_pass_rate": "SQL 安全通过率",
    "error_rate": "运行错误率",
}


def _pct(value) -> str:
    if value is None:
        return "N/A"
    return f"{float(value) * 100:.1f}%"


def _status_class(passed: bool) -> str:
    return "pass" if passed else "fail"


def render_dashboard(report: dict, output_path: Path) -> Path:
    metrics = report.get("metrics") or {}
    cases = report.get("cases") or []
    failures = report.get("failure_counts") or {}
    dataset = report.get("dataset") or {}
    gate = report.get("gate") or {}
    metadata = report.get("metadata") or {}

    cards = []
    for key, value in metrics.items():
        if key not in METRIC_LABELS:
            continue
        width = 0 if value is None else max(0, min(100, float(value) * 100))
        cards.append(
            f"""
            <div class="card">
              <div class="label">{html.escape(METRIC_LABELS[key])}</div>
              <div class="value">{_pct(value)}</div>
              <div class="bar"><span style="width:{width:.1f}%"></span></div>
            </div>"""
        )

    failure_rows = "".join(
        f"<tr><td>{html.escape(name)}</td><td>{count}</td></tr>"
        for name, count in failures.items()
    ) or '<tr><td colspan="2">无失败</td></tr>'

    case_rows = []
    for case in cases:
        passed = bool(case.get("passed"))
        case_rows.append(
            f"""
            <tr>
              <td class="{'pass' if passed else 'fail'}">{'PASS' if passed else 'FAIL'}</td>
              <td>{html.escape(str(case.get('case_id', '')))}</td>
              <td>{html.escape(str(case.get('category', '')))}</td>
              <td>{html.escape(str(case.get('question', '')))}</td>
              <td>{html.escape(str(case.get('stage', '')))}</td>
              <td>{html.escape(str(case.get('failure_type', 'ok')))}</td>
              <td>{html.escape(str(case.get('node_count', 0)))}</td>
              <td>{html.escape(str(case.get('tokens', 0)))}</td>
              <td>{html.escape(str(case.get('reason') or ''))}</td>
            </tr>"""
        )

    if not gate:
        gate_text, gate_class = "未启用", ""
    elif gate.get("passed"):
        gate_text, gate_class = "通过", "pass"
    else:
        gate_text, gate_class = "未通过", "fail"
    generated = html.escape(str(metadata.get("generated_at") or report.get("generated_at") or ""))
    version = html.escape(str(dataset.get("version") or ""))
    dataset_sha = html.escape(str(dataset.get("sha256") or "")[:16])
    commit = html.escape(str((metadata.get("git") or {}).get("commit") or "N/A")[:12])
    model = html.escape(str(report.get("model") or "N/A"))
    mode = html.escape(str(report.get("mode") or ""))
    agent = report.get("agent")
    title = "NL2SQL 评测看板" if not agent or agent == "nl2sql_semantic" else f"{html.escape(str(agent))} 评测看板"

    content = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{title}</title>
  <style>
    :root {{ color-scheme: light; --bg:#f6f7f9; --ink:#17202a; --muted:#667085; --line:#e4e7ec;
      --pass:#067647; --fail:#b42318; --accent:#175cd3; }}
    * {{ box-sizing: border-box; }}
    body {{ margin:0; background:var(--bg); color:var(--ink);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", sans-serif; }}
    .wrap {{ max-width: 1240px; margin: 0 auto; padding: 32px 24px 56px; }}
    h1 {{ margin: 0 0 6px; font-size: 28px; }}
    .sub {{ color: var(--muted); font-size: 14px; margin-bottom: 24px; }}
    .cards {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 14px; }}
    .card {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:18px; }}
    .label {{ color:var(--muted); font-size:13px; margin-bottom:8px; }}
    .value {{ font-size:30px; font-weight:700; letter-spacing:-.5px; }}
    .bar {{ height:6px; background:#eef2f6; border-radius:999px; margin-top:12px; overflow:hidden; }}
    .bar span {{ display:block; height:100%; background:var(--accent); border-radius:999px; }}
    .grid {{ display:grid; grid-template-columns: 1fr 1fr; gap:18px; margin-top:22px; }}
    .panel {{ background:#fff; border:1px solid var(--line); border-radius:12px; padding:20px; }}
    .panel h2 {{ margin:0 0 14px; font-size:17px; }}
    table {{ width:100%; border-collapse:collapse; font-size:13px; }}
    th {{ text-align:left; color:var(--muted); font-weight:600; border-bottom:1px solid var(--line); padding:8px; }}
    td {{ border-bottom:1px solid #f0f2f5; padding:8px; vertical-align:top; }}
    .pass {{ color:var(--pass); font-weight:700; }}
    .fail {{ color:var(--fail); font-weight:700; }}
    .meta {{ display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap:10px 24px; }}
    .meta div {{ font-size:13px; color:var(--muted); }}
    .meta strong {{ color:var(--ink); display:block; margin-top:2px; word-break:break-all; }}
    details {{ margin-top:22px; }}
    pre {{ background:#0f172a; color:#dbeafe; padding:16px; border-radius:10px; overflow:auto; font-size:12px; }}
    @media (max-width: 900px) {{ .grid {{ grid-template-columns: 1fr; }} }}
  </style>
</head>
<body>
<div class="wrap">
  <h1>{title}</h1>
  <div class="sub">{mode} · {generated} · 数据集 {version} · sha {dataset_sha} · model {model}</div>
  <div class="cards">{''.join(cards)}</div>
  <div class="grid">
    <div class="panel">
      <h2>回归门禁：<span class="{gate_class}">{gate_text}</span></h2>
      <div class="meta">
        <div>数据集用例<strong>{dataset.get('cases', 0)}</strong></div>
        <div>代码 commit<strong>{commit}</strong></div>
        <div>通过用例<strong>{sum(1 for c in cases if c.get('passed'))}</strong></div>
        <div>失败用例<strong>{sum(1 for c in cases if not c.get('passed'))}</strong></div>
        <div>带节点 trace<strong>{metrics.get('node_trace_cases', 0)}</strong></div>
        <div>总 token<strong>{metrics.get('total_tokens', 0)}</strong></div>
        <div>单题平均 token<strong>{metrics.get('avg_tokens', 0)}</strong></div>
      </div>
    </div>
    <div class="panel">
      <h2>失败分类</h2>
      <table><thead><tr><th>类型</th><th>数量</th></tr></thead><tbody>{failure_rows}</tbody></table>
    </div>
  </div>
  <div class="panel" style="margin-top:18px">
    <h2>用例明细</h2>
    <table>
      <thead><tr><th>结果</th><th>case_id</th><th>类别</th><th>问题</th><th>阶段</th><th>失败类型</th><th>节点数</th><th>token</th><th>原因</th></tr></thead>
      <tbody>{''.join(case_rows)}</tbody>
    </table>
  </div>
  <details>
    <summary>运行元数据</summary>
    <pre>{html.escape(json.dumps(metadata, ensure_ascii=False, indent=2))}</pre>
  </details>
</div>
</body>
</html>"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")
    return output_path
