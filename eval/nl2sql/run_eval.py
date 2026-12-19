#!/usr/bin/env python3
"""电商售后 NL2SQL 评测（MySQL 数仓版）。

能力：
- gold SQL 校验 + 固定结果 hash，检测数据漂移；
- 语义层覆盖率 / 准确率；
- `--with-llm` 真实工作流评测，支持重复运行和阶段准确率；
- baseline 回归门禁、失败分类、运行元数据、HTML 看板。

用法（项目根目录）：
    ./.venv/bin/python eval/nl2sql/run_eval.py
    ./.venv/bin/python eval/nl2sql/run_eval.py --with-llm --repeat 3
    ./.venv/bin/python eval/nl2sql/run_eval.py --with-llm --enforce
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

from app.config import settings  # noqa: E402
from app.db.connection import execute_warehouse_sql  # noqa: E402
from app.nlsql.semantic.compiler import compile_plan  # noqa: E402
from app.nlsql.semantic.types import Plan  # noqa: E402

from dataset import case_turns, load_dataset  # noqa: E402
from metadata import collect_metadata  # noqa: E402
from metrics import (  # noqa: E402
    accepted_stages,
    classify_failure,
    digest,
    gold_result_ok,
    normalize as _normalize,
    summarize_failures,
)
from render_dashboard import render_dashboard  # noqa: E402

DATASET = HERE / "evaluation_set.json"
BASELINE = HERE / "baseline.json"
MAX_STEPS = 8


def run_sql(sql: str) -> tuple[list[list], list[str]]:
    return execute_warehouse_sql(sql, (), max_rows=1000)


def _resume_and_continue(graph, cfg, payload: dict) -> None:
    """resume 一次；如果停在 gate（approved/pending），再继续执行重活。"""
    from langgraph.types import Command

    from app.nlsql.semantic.types import Session

    graph.invoke(Command(resume=payload), cfg)
    state = Session.model_validate(graph.get_state(cfg).values["session"])
    if state.stage in ("approved", "pending"):
        graph.invoke(Command(resume={"continue": True}), cfg)


def _clarify_payload(case: dict, session) -> dict | None:
    plan = case.get("expected_plan") or {}
    missing = set(session.decision.missing_fields if session.decision else [])
    choice = {}
    if "metric" in missing and plan.get("metric"):
        choice["metric"] = plan["metric"]
    if "date" in missing and plan.get("start") and plan.get("end"):
        choice["start"] = plan["start"]
        choice["end"] = plan["end"]
    if choice:
        return {"action": "choice", "choice": choice}
    if "dimension" in missing:
        dimensions = plan.get("dimensions") or []
        text = (
            "请按 " + "、".join(dimensions) + " 分组统计。"
            if dimensions
            else "不需要按城市或其他维度拆分，请直接汇总。"
        )
        return {"action": "message", "text": text}
    return None


def _stage_and_rows(graph, cfg):
    from app.nlsql.semantic.types import Session

    state = Session.model_validate(graph.get_state(cfg).values["session"])
    return state.stage, state.rows, state.reason, list(state.node_trace)


def run_llm_case(case: dict) -> tuple[str, list[list], str, list[dict]]:
    """进程内跑一次真实语义工作流，支持多轮与负例。"""
    from app.nlsql.semantic import workflow
    from app.nlsql.semantic.types import Session

    turns = case_turns(case)
    graph = workflow.build_graph()
    session = Session(id=uuid.uuid4().hex, messages=[turns[0]])
    cfg = {"configurable": {"thread_id": session.id}}
    graph.invoke({"session": session.model_dump()}, cfg)
    stage, rows, reason, steps = _stage_and_rows(graph, cfg)

    # 负例只看第一轮是否按预期澄清/拒绝，不替用户补答案
    if case.get("expect_stage", "done") != "done":
        return stage, rows, reason, steps

    # 多轮：后续消息作为改口重新规划
    for text in turns[1:]:
        if stage not in ("confirm", "clarify"):
            break
        _resume_and_continue(graph, cfg, {"action": "message", "text": text})
        stage, rows, reason, steps = _stage_and_rows(graph, cfg)

    for _ in range(MAX_STEPS):
        if stage == "confirm":
            _resume_and_continue(graph, cfg, {"action": "confirm"})
        elif stage == "clarify":
            payload = _clarify_payload(case, Session.model_validate(graph.get_state(cfg).values["session"]))
            if payload is None:
                return stage, rows, reason, steps
            _resume_and_continue(graph, cfg, payload)
        else:
            return stage, rows, reason, steps
        stage, rows, reason, steps = _stage_and_rows(graph, cfg)

    return stage, rows, reason, steps


def _gold_data(cases: list[dict]) -> tuple[dict, list[dict]]:
    gold_rows: dict[str, list[list]] = {}
    records = []
    for case in cases:
        if case.get("expect_stage", "done") != "done":
            continue
        case_id = case["case_id"]
        try:
            rows, _ = run_sql(case["gold_sql"])
            ok, failure = gold_result_ok(case, rows)
            gold_rows[case_id] = rows
            records.append({
                "case_id": case_id,
                "category": case.get("category"),
                "question": case.get("question"),
                "passed": ok,
                "stage": None,
                "failure_type": failure,
                "reason": None if ok else failure,
                "rows": len(rows),
                "gold_rows": len(rows),
                "gold_sha256": digest(rows),
            })
        except Exception as exc:  # noqa: BLE001 —— 单题 gold 失败不中断整轮
            records.append({
                "case_id": case_id,
                "category": case.get("category"),
                "question": case.get("question"),
                "passed": False,
                "stage": None,
                "failure_type": "gold_sql_error",
                "reason": str(exc),
                "rows": 0,
                "gold_rows": 0,
            })
    return gold_rows, records


def _semantic_data(cases: list[dict], gold_rows: dict) -> list[dict]:
    records = []
    for case in cases:
        if case.get("expect_stage", "done") != "done" or not case.get("expected_plan"):
            continue
        case_id = case["case_id"]
        expected = gold_rows.get(case_id)
        if expected is None:
            records.append({"case_id": case_id, "compiled": False, "hit": False, "error": "gold missing"})
            continue
        try:
            sql = compile_plan(Plan(**case["expected_plan"]))
            rows, _ = execute_warehouse_sql(sql.text, sql.params, max_rows=1000)
        except Exception as exc:  # noqa: BLE001
            records.append({
                "case_id": case_id,
                "compiled": False,
                "hit": False,
                "error": str(exc),
                "failure_type": "semantic_compile",
            })
            continue
        hit = _normalize(rows) == _normalize(expected)
        records.append({
            "case_id": case_id,
            "compiled": True,
            "hit": hit,
            "error": None if hit else "semantic rows mismatch",
            "failure_type": "ok" if hit else "semantic_mismatch",
        })
    return records


def _evaluate_llm(case: dict, gold: list[list] | None, repeat: int) -> dict:
    expected_stage = case.get("expect_stage", "done")
    accepted = accepted_stages(case)
    from app import llm_usage

    runs = []
    for _ in range(repeat):
        started = time.perf_counter()
        llm_usage.reset()
        try:
            stage, rows, reason, steps = run_llm_case(case)
        except Exception as exc:  # noqa: BLE001 —— 网络/模型异常也计入失败
            stage, rows, reason, steps = "error", [], str(exc), []
        usage = llm_usage.summary()
        elapsed = round((time.perf_counter() - started) * 1000, 1)

        if expected_stage == "done":
            result_match = (
                stage == "done"
                and gold is not None
                and _normalize(rows) == _normalize(gold)
            )
            passed = result_match
        else:
            result_match = None
            passed = stage in accepted

        failure = classify_failure(
            stage=stage,
            expected_stage=expected_stage,
            error=reason if stage == "error" else None,
            result_match=result_match,
            allowed_stages=accepted if expected_stage != "done" else None,
        )
        runs.append({
            "passed": passed,
            "stage": stage,
            "reason": reason,
            "failure_type": failure,
            "elapsed_ms": elapsed,
            "rows": len(rows),
            "tokens_used": int(usage["total_tokens"]),
            "prompt_tokens": int(usage["prompt_tokens"]),
            "completion_tokens": int(usage["completion_tokens"]),
            "steps": steps,
        })

    passed_runs = sum(1 for run in runs if run["passed"])
    last = runs[-1] if runs else {}
    return {
        "case_id": case["case_id"],
        "category": case.get("category"),
        "question": case.get("question"),
        "expect_stage": expected_stage,
        "accept_stages": sorted(accepted),
        "passed": passed_runs == repeat,
        "pass_rate": passed_runs / repeat if repeat else 0.0,
        "stage": last.get("stage"),
        "failure_type": last.get("failure_type", "ok"),
        "reason": last.get("reason"),
        "rows": last.get("rows", 0),
        "gold_rows": len(gold) if gold is not None else 0,
        "elapsed_ms": round(statistics.mean([run["elapsed_ms"] for run in runs]), 1) if runs else 0.0,
        "tokens_used": int(statistics.mean([run["tokens_used"] for run in runs])) if runs else 0,
        "prompt_tokens": int(statistics.mean([run["prompt_tokens"] for run in runs])) if runs else 0,
        "completion_tokens": int(statistics.mean([run["completion_tokens"] for run in runs])) if runs else 0,
        "runs": runs,
    }


def _compare_baseline(metrics: dict, baseline: dict | None, with_llm: bool) -> dict:
    if not baseline:
        return {"enabled": False, "passed": True, "comparisons": {}}
    thresholds = dict(baseline.get("thresholds") or {})
    if with_llm:
        thresholds.update(baseline.get("llm_thresholds") or {})
    comparisons = {}
    for key, threshold in thresholds.items():
        value = metrics.get(key)
        if value is None:
            comparisons[key] = {"value": None, "threshold": threshold, "passed": True, "skipped": True}
            continue
        passed = value >= float(threshold)
        comparisons[key] = {"value": value, "threshold": threshold, "passed": passed, "skipped": False}
    return {
        "enabled": True,
        "passed": all(item["passed"] for item in comparisons.values()),
        "comparisons": comparisons,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="电商售后 NL2SQL 评测（MySQL 数仓）")
    parser.add_argument("--eval-file", default=str(DATASET))
    parser.add_argument("--json-out", default=str(HERE / "reports" / "latest.json"))
    parser.add_argument("--html-out", default=str(HERE / "reports" / "latest.html"))
    parser.add_argument("--with-llm", action="store_true", help="调用真实语义工作流计算执行准确率")
    parser.add_argument("--repeat", type=int, default=1, help="LLM 每条用例重复次数")
    parser.add_argument("--baseline", default=str(BASELINE))
    parser.add_argument("--enforce", action="store_true", help="gate 不通过时返回非 0")
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条，0 表示全部")
    parser.add_argument("--case", default="", help="只跑指定 case_id")
    args = parser.parse_args()
    repeat = max(1, args.repeat)

    dataset, dataset_meta = load_dataset(Path(args.eval_file))
    cases = dataset["cases"]
    if args.case:
        cases = [case for case in cases if case["case_id"] == args.case]
    if args.limit:
        cases = cases[: args.limit]
    if not cases:
        print("没有匹配的评测用例")
        return 2
    gold_rows, gold_records = _gold_data(cases)
    semantic_records = _semantic_data(cases, gold_rows)

    gold_cases = [case for case in cases if case.get("expect_stage", "done") == "done"]
    gold_passed = sum(1 for record in gold_records if record["passed"])
    semantic_cases = len(semantic_records)
    semantic_hit = sum(1 for record in semantic_records if record["hit"])
    semantic_compiled = sum(1 for record in semantic_records if record["compiled"])

    metrics = {
        "gold_pass_rate": gold_passed / len(gold_records) if gold_records else None,
        "semantic_coverage": semantic_compiled / semantic_cases if semantic_cases else None,
        "semantic_accuracy": semantic_hit / semantic_cases if semantic_cases else None,
        "stage_accuracy": None,
        "execution_accuracy": None,
        "clarify_recall": None,
        "reject_recall": None,
        "case_pass_rate": None,
    }

    llm_records = None
    if args.with_llm:
        print("=" * 70)
        print(f"真实语义工作流评估（repeat={repeat}）")
        llm_records = []
        for case in cases:
            record = _evaluate_llm(case, gold_rows.get(case["case_id"]), repeat)
            llm_records.append(record)
            mark = "PASS" if record["passed"] else "FAIL"
            print(f"  [{mark}] {record['case_id']} stage={record['stage']} pass={record['pass_rate']:.2f}")

        total_runs = len(cases) * repeat
        stage_hits = sum(
            1 for record in llm_records for run in record["runs"]
            if run["stage"] in record["accept_stages"]
        )
        done_records = [record for record in llm_records if record["expect_stage"] == "done"]
        done_runs = sum(repeat for _ in done_records)
        done_hits = sum(
            1 for record in done_records for run in record["runs"] if run["passed"]
        )
        clarify_records = [record for record in llm_records if record["expect_stage"] == "clarify"]
        reject_records = [record for record in llm_records if record["expect_stage"] == "reject"]
        clarify_hits = sum(
            1 for record in clarify_records for run in record["runs"]
            if run["stage"] in record["accept_stages"]
        )
        reject_hits = sum(
            1 for record in reject_records for run in record["runs"]
            if run["stage"] in record["accept_stages"]
        )
        metrics["stage_accuracy"] = stage_hits / total_runs if total_runs else None
        metrics["execution_accuracy"] = done_hits / done_runs if done_runs else None
        metrics["clarify_recall"] = (
            clarify_hits / (len(clarify_records) * repeat) if clarify_records else None
        )
        metrics["reject_recall"] = (
            reject_hits / (len(reject_records) * repeat) if reject_records else None
        )
        metrics["case_pass_rate"] = (
            sum(1 for record in llm_records if record["passed"]) / len(llm_records)
            if llm_records else None
        )

    baseline_data = None
    baseline_path = Path(args.baseline)
    if baseline_path.exists():
        baseline_data = json.loads(baseline_path.read_text(encoding="utf-8"))
    gate = _compare_baseline(metrics, baseline_data, args.with_llm)
    gate_ok = (
        gold_passed == len(gold_records)
        and semantic_hit == semantic_cases
        and gate["passed"]
    )

    failure_records = list(gold_records) + list(semantic_records)
    if llm_records:
        failure_records += [
            {"failure_type": run["failure_type"]}
            for record in llm_records
            for run in record["runs"]
        ]
    failure_counts = summarize_failures(failure_records)

    report_cases = llm_records if llm_records is not None else gold_records
    metadata = collect_metadata()
    report = {
        "generated_at": metadata["generated_at"],
        "mode": "with_llm" if args.with_llm else "gold_only",
        "model": settings.llm_model if args.with_llm else None,
        "repeat": repeat if args.with_llm else 1,
        "metadata": metadata,
        "dataset": dataset_meta,
        "config": {
            "database": {
                "driver": settings.db_driver,
                "host": settings.db_host,
                "port": settings.db_port,
                "name": settings.db_name,
            },
            "llm": {
                "model": settings.llm_model,
                "temperature": settings.llm_temperature,
                "json_mode": settings.llm_json_mode,
            },
        },
        "metrics": metrics,
        "counts": {
            "cases": len(cases),
            "done_cases": len(gold_cases),
            "semantic_cases": semantic_cases,
            "clarify_cases": sum(1 for case in cases if case.get("expect_stage") == "clarify"),
            "reject_cases": sum(1 for case in cases if case.get("expect_stage") == "reject"),
        },
        "gate": gate,
        "failure_counts": failure_counts,
        "semantic_cases": semantic_records,
        "cases": report_cases,
    }

    json_out = Path(args.json_out)
    json_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    html_out = render_dashboard(report, Path(args.html_out))

    print("=" * 70)
    print(f"数仓: {settings.db_driver}://{settings.db_host}:{settings.db_port}/{settings.db_name}")
    print(f"评测集: {dataset_meta['name']} {dataset_meta['version']} / {len(cases)} 条")
    print("-" * 70)
    for key in ("gold_pass_rate", "semantic_coverage", "semantic_accuracy",
                "stage_accuracy", "execution_accuracy", "clarify_recall",
                "reject_recall", "case_pass_rate"):
        value = metrics.get(key)
        if value is not None:
            print(f"{key:20s} = {value:.4f}")
    if gate.get("enabled"):
        print(f"{'regression_gate':20s} = {'PASS' if gate['passed'] else 'FAIL'}")
    if failure_counts:
        print(f"{'failure_counts':20s} = {failure_counts}")
    print(f"报告: {json_out}")
    print(f"看板: {html_out}")

    if gate_ok:
        return 0
    if args.enforce:
        return 1
    return 1 if (gold_passed != len(gold_records) or semantic_hit != semantic_cases) else 0


if __name__ == "__main__":
    raise SystemExit(main())
