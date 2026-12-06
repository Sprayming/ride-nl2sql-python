"""评测集加载与校验。"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

VALID_STAGES = {"done", "clarify", "reject"}


class DatasetError(ValueError):
    pass


def dataset_sha256(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def case_turns(case: dict) -> list[str]:
    turns = case.get("turns")
    if isinstance(turns, list) and turns:
        return [str(item) for item in turns]
    return [str(case["question"])]


def validate_dataset(data: dict) -> None:
    errors: list[str] = []
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise DatasetError("评测集缺少 cases")

    seen: set[str] = set()
    for index, case in enumerate(cases):
        prefix = f"cases[{index}]"
        case_id = case.get("case_id")
        if not case_id:
            errors.append(f"{prefix} 缺少 case_id")
            continue
        if case_id in seen:
            errors.append(f"{case_id} 重复")
        seen.add(case_id)
        if not case.get("question") and not case.get("turns"):
            errors.append(f"{case_id} 缺少 question/turns")
        stage = case.get("expect_stage", "done")
        if stage not in VALID_STAGES:
            errors.append(f"{case_id} expect_stage 非法: {stage}")
        accept_stages = case.get("accept_stages")
        if accept_stages is not None:
            if not isinstance(accept_stages, list):
                errors.append(f"{case_id} accept_stages 必须是数组")
            elif any(item not in VALID_STAGES for item in accept_stages):
                errors.append(f"{case_id} accept_stages 含非法阶段")
        if stage == "done":
            if not case.get("gold_sql"):
                errors.append(f"{case_id} 是 done 用例但缺少 gold_sql")
            if not any(key in case for key in ("expected", "expected_rows", "gold_sha256")):
                errors.append(f"{case_id} 缺少 expected/expected_rows/gold_sha256")
        if "tags" in case and not isinstance(case["tags"], list):
            errors.append(f"{case_id} tags 必须是数组")

    if errors:
        raise DatasetError("评测集校验失败：\n" + "\n".join(errors))


def load_dataset(path: Path) -> tuple[dict, dict[str, Any]]:
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    validate_dataset(data)
    meta = {
        "name": data.get("name", "ride_nl2sql"),
        "version": data.get("version", "unknown"),
        "schema_version": data.get("schema_version"),
        "sha256": dataset_sha256(raw),
        "cases": len(data["cases"]),
        "updated_at": data.get("updated_at"),
    }
    return data, meta
