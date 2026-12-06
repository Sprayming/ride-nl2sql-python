"""评测指标与失败分类：保持 CLI、E2E 和看板使用同一套口径。"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, List, Sequence


def cell(value: Any) -> Any:
    """把驱动返回值归一化：Decimal/float 统一成 6 位小数，日期转 ISO 字符串。"""
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, Decimal):
        return round(float(value), 6)
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def normalize(rows: Iterable[Sequence]) -> List[tuple]:
    return sorted((tuple(cell(value) for value in row) for row in rows), key=repr)


def digest(rows: Iterable[Sequence]) -> str:
    payload = json.dumps(normalize(rows), ensure_ascii=False, default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def close_enough(actual: Any, expected: Any) -> bool:
    if actual is None or expected is None:
        return actual == expected
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            number = float(actual)
        except (TypeError, ValueError):
            return False
        return abs(number - float(expected)) <= max(1e-6, abs(float(expected)) * 1e-6)
    return str(actual) == str(expected)


def gold_result_ok(case: dict, rows: List[list]) -> tuple[bool, str]:
    """校验 gold SQL 结果：固定 hash 优先，其次标量/行数。"""
    expected_digest = case.get("gold_sha256")
    if expected_digest and digest(rows) != expected_digest:
        return False, "data_drift"
    if "expected" in case:
        actual = rows[0][0] if rows else None
        return (True, "ok") if close_enough(actual, case["expected"]) else (False, "gold_mismatch")
    if "expected_rows" in case:
        return (True, "ok") if len(rows) == case["expected_rows"] else (False, "gold_row_mismatch")
    return (True, "ok") if rows else (False, "gold_empty")


def accepted_stages(case: dict) -> set[str]:
    stages = set(case.get("accept_stages") or [])
    stages.add(case.get("expect_stage", "done"))
    return stages


def stage_ok(case: dict, stage: str) -> bool:
    return stage in accepted_stages(case)


def result_ok(case: dict, rows: List[list], gold_rows: List[list]) -> bool:
    if case.get("expect_stage", "done") != "done":
        return False
    return normalize(rows) == normalize(gold_rows)


def classify_failure(
    *,
    stage: str | None,
    expected_stage: str,
    error: str | None = None,
    gold_ok: bool = True,
    result_match: bool | None = None,
    semantic: bool = False,
    allowed_stages: set[str] | None = None,
) -> str:
    """把失败归到可统计的类别；成功返回 ok。"""
    if error:
        if "gold SQL" in error:
            return "gold_sql_error"
        if semantic:
            return "semantic_compile"
        return "llm_error"
    if not gold_ok:
        return "data_drift"
    if stage is None:
        return "missing_stage"
    if stage != expected_stage:
        if allowed_stages and stage in allowed_stages:
            return "ok"
        return "stage_mismatch"
    if expected_stage == "done" and result_match is False:
        return "result_mismatch"
    return "ok"


def summarize_failures(records: Iterable[dict]) -> dict:
    counts: dict = {}
    for record in records:
        failure = record.get("failure_type") or "ok"
        if failure == "ok":
            continue
        counts[failure] = counts.get(failure, 0) + 1
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
