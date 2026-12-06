"""
NL2SQL 评测集集成测试

目标：保证 evaluation_set.json 的结构正确、gold SQL 可执行，
且 expected_plan 能被语义层编译到与 gold 一致的结果。
需要 MySQL 数仓可用；不可用时自动跳过依赖数据库的用例。
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app.db.connection import execute_warehouse_sql  # noqa: E402
from app.nlsql.semantic.compiler import compile_plan  # noqa: E402
from app.nlsql.semantic.types import Plan  # noqa: E402
from eval.nl2sql.run_eval import _normalize  # noqa: E402
from eval.nl2sql.metrics import gold_result_ok  # noqa: E402

EVAL_FILE = ROOT / "eval" / "nl2sql" / "evaluation_set.json"
PAYLOAD = json.loads(EVAL_FILE.read_text(encoding="utf-8"))
CASES = PAYLOAD["cases"]


@pytest.fixture(scope="session")
def warehouse():
    try:
        execute_warehouse_sql("SELECT 1", max_rows=1)
    except Exception as exc:  # noqa: BLE001 —— 无 MySQL 环境时跳过数据库用例
        pytest.skip(f"数仓不可用，跳过数据库用例：{exc}")
    return True


def test_dataset_shape() -> None:
    assert PAYLOAD.get("version")
    assert len(CASES) >= 30
    ids = [case["case_id"] for case in CASES]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("case", CASES, ids=[case["case_id"] for case in CASES])
def test_case_is_readonly_select(case: dict) -> None:
    if not case.get("gold_sql"):
        pytest.skip("负例没有 gold SQL")
    sql_upper = case["gold_sql"].strip().upper()
    assert sql_upper.startswith("SELECT"), f"{case['case_id']} 必须是只读 SELECT"


@pytest.mark.parametrize("case", CASES, ids=[case["case_id"] for case in CASES])
def test_expected_plan_compiles(case: dict) -> None:
    if not case.get("expected_plan"):
        pytest.skip("负例 / 边界用例没有语义计划")
    plan = Plan(**case["expected_plan"])
    sql = compile_plan(plan)
    assert sql.text.startswith("SELECT")
    assert sql.text.endswith("LIMIT 1001")


@pytest.mark.parametrize("case", CASES, ids=[case["case_id"] for case in CASES])
def test_gold_sql_and_semantic_layer_agree(warehouse, case: dict) -> None:
    if case.get("expect_stage", "done") != "done":
        pytest.skip("负例不执行 gold SQL")
    gold_rows, _ = execute_warehouse_sql(case["gold_sql"], max_rows=1000)
    ok, failure = gold_result_ok(case, gold_rows)
    assert ok, f"{case['case_id']} gold 校验失败: {failure}"

    if not case.get("expected_plan"):
        return
    sql = compile_plan(Plan(**case["expected_plan"]))
    semantic_rows, _ = execute_warehouse_sql(sql.text, sql.params, max_rows=1000)
    assert _normalize(semantic_rows) == _normalize(gold_rows), f"{case['case_id']} 语义层与 gold 不一致"
