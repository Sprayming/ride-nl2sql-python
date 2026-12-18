"""记录评测运行环境：代码、提示词、Schema、数据快照。"""

from __future__ import annotations

import hashlib
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
RESOURCE_DIR = ROOT / "app" / "nlsql" / "semantic" / "resources"


def _sha256(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _git(args: list[str]) -> str | None:
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=2,
            check=False,
        )
    except Exception:  # noqa: BLE001 —— 非 git 环境不影响评测
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def _json_value(value):
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return value


def _db_snapshot() -> dict:
    try:
        from app.db.connection import execute_warehouse_sql

        snapshot = {}
        for table in ("ads_order_day_metric", "ads_after_sale_day_metric", "ads_buyer_day_metric"):
            rows, _ = execute_warehouse_sql(
                f"SELECT MIN(dt), MAX(dt), COUNT(*) FROM {table}", (), max_rows=5
            )
            snapshot[table] = {
                "min_dt": _json_value(rows[0][0]) if rows else None,
                "max_dt": _json_value(rows[0][1]) if rows else None,
                "rows": _json_value(rows[0][2]) if rows else None,
            }
        return snapshot
    except Exception as exc:  # noqa: BLE001 —— 数据源异常记录原文
        return {"error": str(exc)}


def collect_metadata() -> dict:
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "git": {
            "commit": _git(["rev-parse", "HEAD"]),
            "branch": _git(["rev-parse", "--abbrev-ref", "HEAD"]),
            "dirty": bool(_git(["status", "--porcelain"])),
        },
        "runtime": {
            "python": sys.version.split()[0],
            "platform": platform.platform(),
        },
        "assets": {
            "policy_sha256": _sha256(RESOURCE_DIR / "policy.txt"),
            "decision_schema_sha256": _sha256(RESOURCE_DIR / "decision-schema.json"),
            "semantic_model_sha256": _sha256(RESOURCE_DIR / "semantic-model.json"),
        },
        "database": _db_snapshot(),
    }
