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
    # 两条业务规则（实物运费、权益卡核销后不可退款）必须有专门用例覆盖
    categories = {case.get("category") for case in CASES}
    assert {"mall_freight", "mall_category", "card_refund"} <= categories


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


# ---------------- 演示数仓的两条业务规则 ----------------

def test_free_zone_freight_is_always_zero(warehouse) -> None:
    """江浙沪包邮：freight_zone=free 的行运费恒为 0。"""
    rows, _ = execute_warehouse_sql(
        "SELECT COUNT(*) FROM ads_goods_day_metric WHERE freight_zone = 'free' AND freight_income <> 0",
        max_rows=10,
    )
    assert rows[0][0] == 0
    rows, _ = execute_warehouse_sql(
        "SELECT ROUND(COALESCE(SUM(freight_income), 0), 2) FROM ads_goods_day_metric "
        "WHERE freight_zone = 'free'",
        max_rows=10,
    )
    assert rows[0][0] == 0.0


def test_remote_zone_freight_is_positive_and_above_first_price(warehouse) -> None:
    """偏远地区：首重 18 元、续重 8 元/kg，运费必须大于 0 且不低于首重价。"""
    rows, _ = execute_warehouse_sql(
        "SELECT COUNT(*) FROM ads_goods_day_metric "
        "WHERE freight_zone = 'remote' AND freight_income < order_count * 18",
        max_rows=10,
    )
    assert rows[0][0] == 0
    rows, _ = execute_warehouse_sql(
        "SELECT MIN(freight_income), MIN(freight_income * 1.0 / order_count), "
        "MIN(order_count) FROM ads_goods_day_metric WHERE freight_zone = 'remote'",
        max_rows=10,
    )
    minimum_total, minimum_avg, minimum_orders = rows[0]
    assert minimum_orders >= 1
    assert minimum_total > 0
    assert minimum_avg >= 18


def test_normal_zone_freight_uses_lower_price(warehouse) -> None:
    rows, _ = execute_warehouse_sql(
        "SELECT COUNT(*) FROM ads_goods_day_metric "
        "WHERE freight_zone = 'normal' AND freight_income < order_count * 6",
        max_rows=10,
    )
    assert rows[0][0] == 0


def test_mall_category_gmv_sums_to_mall_gmv(warehouse) -> None:
    """同一城市日各品类 GMV 之和等于商城 GMV。"""
    rows, _ = execute_warehouse_sql(
        "SELECT COUNT(*) FROM ("
        "SELECT dt, city_name FROM ads_mall_category_day "
        "GROUP BY dt, city_name, mall_gmv HAVING ABS(SUM(gmv) - MAX(mall_gmv)) > 0.01)",
        max_rows=10,
    )
    assert rows[0][0] == 0


def test_card_redeemed_refund_is_never_approved(warehouse) -> None:
    """权益卡核销后不可退款：通过量只来自未核销申请，退款金额不超过申请金额。"""
    rows, _ = execute_warehouse_sql(
        "SELECT COUNT(*) FROM ads_card_refund_day_metric "
        "WHERE approved_cnt + redeemed_reject_cnt > apply_cnt "
        "OR refund_amount > apply_amount + 0.01 OR approved_cnt < 0",
        max_rows=10,
    )
    assert rows[0][0] == 0
    rows, _ = execute_warehouse_sql(
        "SELECT SUM(redeemed_reject_cnt), SUM(approved_cnt), SUM(apply_cnt) "
        "FROM ads_card_refund_day_metric",
        max_rows=10,
    )
    rejected, approved, applied = rows[0]
    assert rejected > 0
    assert approved + rejected <= applied
