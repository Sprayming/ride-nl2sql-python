#!/usr/bin/env python3
"""HTTP 端到端评测：真实服务 + 真实模型 + 真实 MySQL + 真实 Redis。

覆盖：
- 确认卡、澄清卡、指标/日期澄清、维度澄清；
- 多轮改口；
- 负例（应澄清 / 应拒绝）、边界日期、空结果、安全用例；
- 重复运行、阶段准确率、失败分类、baseline 门禁、HTML 看板。

用法（先启动服务）：
    ./.venv/bin/python eval/nl2sql/run_e2e_eval.py
    ./.venv/bin/python eval/nl2sql/run_e2e_eval.py --case gmv_2026_09
    ./.venv/bin/python eval/nl2sql/run_e2e_eval.py --repeat 2 --enforce
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from dataset import case_turns, load_dataset  # noqa: E402
from metadata import collect_metadata  # noqa: E402
from metrics import accepted_stages, classify_failure, result_ok, summarize_failures  # noqa: E402
from render_dashboard import render_dashboard  # noqa: E402
from run_eval import run_sql  # noqa: E402

DATASET = HERE / "evaluation_set.json"
BASELINE = HERE / "baseline.json"
MAX_STEPS = 8


# 端到端评测以服务账号身份调用：业务接口已要求登录，不带 token 会被 401 拦截。
# 优先用 --token；未提供则用 --username/--password 登录一次拿 token。
_TOKEN: str | None = None


def _login(base_url: str, username: str, password: str) -> str:
    data = json.dumps({"username": username, "password": password}).encode("utf-8")
    request = urllib.request.Request(
        base_url.rstrip("/") + "/api/auth/login",
        data=data,
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        body = json.loads(response.read().decode("utf-8"))
    token = body.get("access_token")
    if not token:
        raise RuntimeError(f"登录失败，未返回 access_token: {body}")
    return token


def _post(base_url: str, path: str, payload: dict, timeout: float) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if _TOKEN:
        headers["Authorization"] = "Bearer " + _TOKEN
    request = urllib.request.Request(
        base_url.rstrip("/") + path,
        data=data,
        method="POST",
        headers=headers,
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body}") from exc


def _choice_for(case: dict, session: dict) -> dict | None:
    plan = case.get("expected_plan") or {}
    decision = session.get("decision") or {}
    missing = set(decision.get("missing_fields") or [])
    choice: dict = {}
    if "metric" in missing and plan.get("metric"):
        choice["metric"] = plan["metric"]
    if "date" in missing and plan.get("start") and plan.get("end"):
        choice["start"] = plan["start"]
        choice["end"] = plan["end"]
    return choice or None


def _clarify_message(case: dict, session: dict) -> str | None:
    plan = case.get("expected_plan") or {}
    decision = session.get("decision") or {}
    missing = set(decision.get("missing_fields") or [])
    if "dimension" not in missing:
        return None
    dimensions = plan.get("dimensions") or []
    if dimensions:
        return "请按 " + "、".join(dimensions) + " 分组统计。"
    return "不需要按城市或其他维度拆分，请直接汇总。"


def _run_once(base_url: str, case: dict, timeout: float) -> dict:
    turns = case_turns(case)
    expected_stage = case.get("expect_stage", "done")
    started = time.perf_counter()
    notes: list[str] = []

    session = _post(base_url, "/api/nlsql/session", {"question": turns[0]}, timeout)
    notes.append("start")

    # 负例只看第一轮：是否按预期澄清/拒绝，不替用户补答案
    if expected_stage != "done":
        elapsed = round((time.perf_counter() - started) * 1000, 1)
        return {
            "stage": session.get("stage"),
            "rows": session.get("rows") or [],
            "reason": session.get("reason"),
            "elapsed_ms": elapsed,
            "notes": notes,
            "node_trace": session.get("node_trace") or [],
            "tokens": session.get("tokens") or 0,
        }

    # 多轮：后续消息作为改口
    for text in turns[1:]:
        if session.get("stage") not in ("confirm", "clarify"):
            break
        session = _post(
            base_url,
            f"/api/nlsql/session/{session['id']}/message",
            {"revision": session.get("revision"), "text": text},
            timeout,
        )
        notes.append(f"message={text}")

    for _ in range(MAX_STEPS):
        stage = session.get("stage")
        if stage == "confirm":
            session = _post(
                base_url,
                f"/api/nlsql/session/{session['id']}/confirm",
                {"revision": session.get("revision")},
                timeout,
            )
            notes.append("confirm")
            continue
        if stage == "clarify":
            choice = _choice_for(case, session)
            if choice is not None:
                session = _post(
                    base_url,
                    f"/api/nlsql/session/{session['id']}/choice",
                    {"revision": session.get("revision"), **choice},
                    timeout,
                )
                notes.append(f"choice={choice}")
                continue
            text = _clarify_message(case, session)
            if text is None:
                break
            session = _post(
                base_url,
                f"/api/nlsql/session/{session['id']}/message",
                {"revision": session.get("revision"), "text": text},
                timeout,
            )
            notes.append(f"message={text}")
            continue
        break

    elapsed = round((time.perf_counter() - started) * 1000, 1)
    return {
        "stage": session.get("stage"),
        "rows": session.get("rows") or [],
        "reason": session.get("reason"),
        "elapsed_ms": elapsed,
        "notes": notes,
        "node_trace": session.get("node_trace") or [],
        "tokens": session.get("tokens") or 0,
    }


def _evaluate_case(
    base_url: str, case: dict, gold_rows, repeat: int, timeout: float, retries: int = 1
) -> dict:
    expected_stage = case.get("expect_stage", "done")
    accepted = accepted_stages(case)
    runs = []
    for _ in range(repeat):
        attempt = 0
        while True:
            try:
                result = _run_once(base_url, case, timeout)
                error = None
            except Exception as exc:  # noqa: BLE001 —— 单次失败不中断整轮
                result = {
                    "stage": "error",
                    "rows": [],
                    "reason": str(exc),
                    "elapsed_ms": 0.0,
                    "notes": [],
                    "node_trace": [],
                    "tokens": 0,
                }
                error = str(exc)
            # 超时/连接错误自动重试；模型答错不重试
            if result["stage"] != "error" or attempt >= retries:
                break
            attempt += 1

        stage = result["stage"]
        if expected_stage == "done" and gold_rows is None and error is None:
            error = "gold SQL 失败"
        if expected_stage == "done":
            result_match = stage == "done" and gold_rows is not None and result_ok(case, result["rows"], gold_rows)
            passed = result_match
        else:
            result_match = None
            passed = stage in accepted
        failure = classify_failure(
            stage=stage,
            expected_stage=expected_stage,
            error=error,
            result_match=result_match,
            allowed_stages=accepted if expected_stage != "done" else None,
        )
        runs.append({
            "passed": passed,
            "stage": stage,
            "reason": result["reason"],
            "failure_type": failure,
            "elapsed_ms": result["elapsed_ms"],
            "rows": len(result["rows"]),
            "notes": result["notes"],
            "node_trace": result["node_trace"],
            "tokens": result["tokens"],
        })

    passed_runs = sum(1 for run in runs if run["passed"])
    last = runs[-1]
    return {
        "case_id": case["case_id"],
        "category": case.get("category"),
        "question": case.get("question"),
        "expect_stage": expected_stage,
        "accept_stages": sorted(accepted),
        "passed": passed_runs == repeat,
        "pass_rate": passed_runs / repeat if repeat else 0.0,
        "stage": last["stage"],
        "failure_type": last["failure_type"],
        "reason": last["reason"],
        "rows": last["rows"],
        "gold_rows": len(gold_rows) if gold_rows is not None else 0,
        "elapsed_ms": round(statistics.mean([run["elapsed_ms"] for run in runs]), 1),
        "tokens": int(statistics.mean([run["tokens"] for run in runs])) if runs else 0,
        "node_trace": last["node_trace"],
        "node_count": len(last["node_trace"]),
        "runs": runs,
    }


def _compare_baseline(metrics: dict, baseline: dict | None) -> dict:
    if not baseline:
        return {"enabled": False, "passed": True, "comparisons": {}}
    thresholds = dict(baseline.get("llm_thresholds") or {})
    thresholds.update(baseline.get("e2e_thresholds") or {})
    comparisons = {}
    for key, threshold in thresholds.items():
        value = metrics.get(key)
        if value is None:
            comparisons[key] = {"value": None, "threshold": threshold, "passed": True, "skipped": True}
            continue
        comparisons[key] = {
            "value": value,
            "threshold": threshold,
            "passed": value >= float(threshold),
            "skipped": False,
        }
    return {
        "enabled": True,
        "passed": all(item["passed"] for item in comparisons.values()),
        "comparisons": comparisons,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="NL2SQL HTTP 端到端评测")
    parser.add_argument("--base-url", default="http://127.0.0.1:8001")
    parser.add_argument("--eval-file", default=str(DATASET))
    parser.add_argument("--json-out", default=str(HERE / "reports" / "e2e_latest.json"))
    parser.add_argument("--html-out", default=str(HERE / "reports" / "e2e_latest.html"))
    parser.add_argument("--baseline", default=str(BASELINE))
    parser.add_argument("--case", default="", help="只跑指定 case_id")
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--retries", type=int, default=1, help="超时/连接错误自动重试次数")
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--enforce", action="store_true", help="gate 不通过时返回非 0")
    # 鉴权：业务接口要求登录。默认用预置 analyst 账号；也可直接传 token 跳过登录
    parser.add_argument("--username", default="analyst", help="登录账号（默认预置 analyst）")
    parser.add_argument("--password", default="Analyst@123", help="登录密码")
    parser.add_argument("--token", default="", help="直接提供 Bearer token，跳过 --username/--password 登录")
    args = parser.parse_args()
    repeat = max(1, args.repeat)

    global _TOKEN
    _TOKEN = args.token or _login(args.base_url, args.username, args.password)

    dataset, dataset_meta = load_dataset(Path(args.eval_file))
    cases = dataset["cases"]
    if args.case:
        cases = [case for case in cases if case["case_id"] == args.case]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("没有匹配的评测用例")
        return 2

    gold: dict[str, list[list] | None] = {}
    for case in cases:
        if case.get("expect_stage", "done") == "done":
            try:
                gold[case["case_id"]] = run_sql(case["gold_sql"])[0]
            except Exception as exc:  # noqa: BLE001
                print(f"  [WARN] gold SQL 失败 {case['case_id']}: {exc}")
                gold[case["case_id"]] = None

    print("=" * 70)
    print(f"服务: {args.base_url}")
    print(f"评测集: {dataset_meta['name']} {dataset_meta['version']} / {len(cases)} 条 / repeat={repeat}")
    print("=" * 70)

    records = []
    for case in cases:
        record = _evaluate_case(
            args.base_url, case, gold.get(case["case_id"]), repeat, args.timeout, args.retries
        )
        records.append(record)
        mark = "PASS" if record["passed"] else "FAIL"
        print(
            f"  [{mark}] {record['case_id']} stage={record['stage']} "
            f"pass={record['pass_rate']:.2f} failure={record['failure_type']}"
        )

    total_runs = len(records) * repeat
    stage_hits = sum(
        1 for record in records for run in record["runs"]
        if run["stage"] in record["accept_stages"]
    )
    done_records = [record for record in records if record["expect_stage"] == "done"]
    done_runs = len(done_records) * repeat
    done_hits = sum(1 for record in done_records for run in record["runs"] if run["passed"])
    clarify_records = [record for record in records if record["expect_stage"] == "clarify"]
    reject_records = [record for record in records if record["expect_stage"] == "reject"]
    clarify_hits = sum(
        1 for record in clarify_records for run in record["runs"]
        if run["stage"] in record["accept_stages"]
    )
    reject_hits = sum(
        1 for record in reject_records for run in record["runs"]
        if run["stage"] in record["accept_stages"]
    )
    run_passed = sum(1 for record in records for run in record["runs"] if run["passed"])

    metrics = {
        "e2e_pass_rate": run_passed / total_runs if total_runs else None,
        "case_pass_rate": sum(1 for record in records if record["passed"]) / len(records) if records else None,
        "stage_accuracy": stage_hits / total_runs if total_runs else None,
        "execution_accuracy": done_hits / done_runs if done_runs else None,
        "clarify_recall": (
            clarify_hits / (len(clarify_records) * repeat) if clarify_records else None
        ),
        "reject_recall": (
            reject_hits / (len(reject_records) * repeat) if reject_records else None
        ),
        # 节点级 trace 覆盖率：有 node_trace 的用例数占总用例数
        "node_trace_cases": sum(1 for record in records if record.get("node_count")),
        # 成本：总 token 与单题平均 token（只统计真正走到模型规划的用例）
        "total_tokens": sum(record.get("tokens") or 0 for record in records),
        "avg_tokens": (
            round(sum(record.get("tokens") or 0 for record in records) / len(records), 1)
            if records else None
        ),
    }

    baseline_data = None
    baseline_path = Path(args.baseline)
    if baseline_path.exists():
        baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
    gate = _compare_baseline(metrics, baseline_data)
    failure_counts = summarize_failures(
        {"failure_type": run["failure_type"]}
        for record in records
        for run in record["runs"]
    )
    metadata = collect_metadata()
    report = {
        "generated_at": metadata["generated_at"],
        "mode": "http_e2e",
        "base_url": args.base_url,
        "repeat": repeat,
        "retries": args.retries,
        "model": None,
        "metadata": metadata,
        "dataset": dataset_meta,
        "metrics": metrics,
        "counts": {
            "cases": len(records),
            "done_cases": len(done_records),
            "clarify_cases": len(clarify_records),
            "reject_cases": len(reject_records),
        },
        "gate": gate,
        "failure_counts": failure_counts,
        "cases": records,
    }

    json_out = Path(args.json_out)
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    html_out = render_dashboard(report, Path(args.html_out))

    print("-" * 70)
    for key, value in metrics.items():
        if value is None:
            continue
        if key in ("node_trace_cases", "total_tokens"):
            print(f"{key:20s} = {int(value)}")
        else:
            print(f"{key:20s} = {value:.4f}")
    if gate.get("enabled"):
        print(f"{'regression_gate':20s} = {'PASS' if gate['passed'] else 'FAIL'}")
    if failure_counts:
        print(f"{'failure_counts':20s} = {failure_counts}")
    print(f"报告: {json_out}")
    print(f"看板: {html_out}")

    gate_ok = gate["passed"] and all(record["passed"] for record in records)
    if gate_ok:
        return 0
    return 1 if args.enforce else 0


if __name__ == "__main__":
    raise SystemExit(main())
