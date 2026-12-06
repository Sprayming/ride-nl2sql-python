"""评测中台自身的测试：数据集契约、结果 hash、失败分类、看板渲染。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eval.nl2sql.dataset import DatasetError, load_dataset, validate_dataset
from eval.nl2sql.metrics import classify_failure, digest, gold_result_ok
from eval.nl2sql.render_dashboard import render_dashboard

ROOT = Path(__file__).resolve().parent.parent
DATASET = ROOT / "eval" / "nl2sql" / "evaluation_set.json"


def test_dataset_contract_and_stage_coverage():
    data, meta = load_dataset(DATASET)
    assert meta["version"] == "v2-enterprise"
    assert meta["cases"] >= 30
    stages = {case.get("expect_stage", "done") for case in data["cases"]}
    assert {"done", "clarify", "reject"} <= stages
    assert any(case.get("turns") and len(case["turns"]) > 1 for case in data["cases"])


def test_dataset_validation_rejects_duplicate_ids():
    data = json.loads(DATASET.read_text(encoding="utf-8"))
    data["cases"] = [data["cases"][0], data["cases"][0]]
    with pytest.raises(DatasetError):
        validate_dataset(data)


def test_gold_digest_detects_data_drift():
    case = {"gold_sha256": digest([[1, 2]])}
    assert gold_result_ok(case, [[1, 2]]) == (True, "ok")
    assert gold_result_ok(case, [[1, 3]]) == (False, "data_drift")


def test_failure_taxonomy():
    assert classify_failure(stage="clarify", expected_stage="clarify") == "ok"
    assert classify_failure(stage="confirm", expected_stage="reject") == "stage_mismatch"
    assert (
        classify_failure(stage="clarify", expected_stage="reject", allowed_stages={"clarify", "reject"})
        == "ok"
    )
    assert (
        classify_failure(stage="done", expected_stage="done", result_match=False)
        == "result_mismatch"
    )


def test_dashboard_renders_self_contained_html(tmp_path):
    report = {
        "mode": "unit",
        "metrics": {"gold_pass_rate": 1.0, "semantic_accuracy": 0.95},
        "dataset": {"version": "v2-enterprise", "sha256": "abc", "cases": 1},
        "gate": {"passed": True},
        "failure_counts": {},
        "metadata": {"generated_at": "now", "git": {"commit": "deadbeef"}},
        "cases": [
            {
                "case_id": "c1",
                "category": "single_metric",
                "question": "成交额",
                "passed": True,
                "stage": "done",
                "failure_type": "ok",
                "reason": None,
            }
        ],
    }
    out = render_dashboard(report, tmp_path / "dashboard.html")
    content = out.read_text(encoding="utf-8")
    assert "NL2SQL 评测看板" in content
    assert "Gold 通过率" in content
    assert "c1" in content
