"""多 Agent 编排的执行 journal：追加式事实日志，支持崩溃后定位恢复点。

语义层的会话状态由 redis_runtime 的 checkpoint 负责；而多 Agent 编排
（/api/query/multi-agent → OrchestratorAgent）此前只有内存里的 steps，
进程一崩就丢了「执行到哪一步」这个事实。本模块补上这一层：

- 每次编排一个 execution_id，编排开始/结束、每个 agent 步骤的 started/finished/
  failed/blocked 都追加一行 JSONL 到 data/audit/execution_journal.jsonl
- 步骤 started 带租约（lease_until）：recover 时若某步骤只有 started、没有后续
  完成事件且租约已过期，就判定为 stuck —— 那正是进程崩溃/中断的位置
- recover(execution_id) 通过重放该 execution 的全部事件算出每个步骤的最终状态，
  给出 resume_from（可从哪一步恢复）

journal 只追加、不改写；写入失败只告警、不阻断业务（与 nlsql/audit 一致）。
"""

from __future__ import annotations

import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

from loguru import logger

from app.monitoring.trace import get_trace_id

_BASE_DIR = Path(__file__).resolve().parent.parent.parent
_DEFAULT_AUDIT_DIR = _BASE_DIR / "data" / "audit"
_JOURNAL_NAME = "execution_journal.jsonl"

# 步骤租约默认时长：started 之后超过这个时间仍无完成事件，即视为卡住
DEFAULT_LEASE_SECONDS = 60


def new_execution_id() -> str:
    return uuid.uuid4().hex[:16]


class ExecutionJournal:
    """追加式执行日志。recover 通过重放事件还原状态，因此崩溃后也能定位进度。"""

    def __init__(self, path: Optional[Path] = None, lease_seconds: int = DEFAULT_LEASE_SECONDS):
        self._path = path or self._default_path()
        self._lease_seconds = lease_seconds

    @staticmethod
    def _default_path() -> Path:
        return Path(os.getenv("NL2SQL_AUDIT_DIR") or _DEFAULT_AUDIT_DIR) / _JOURNAL_NAME

    # ---------- 写入 ----------

    def _append(self, record: Dict[str, Any]) -> None:
        record = {
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "trace_id": get_trace_id(),
            **record,
        }
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
        except OSError as exc:  # noqa: BLE001 —— 落盘失败不阻断业务
            logger.warning("执行 journal 写入失败: {}", exc)

    def start_execution(self, execution_id: str, *, actor: str = "", question: str = "") -> None:
        self._append({
            "execution_id": execution_id,
            "event": "execution_started",
            "actor": actor,
            "question": question,
        })

    def finish_execution(self, execution_id: str, *, status: str = "done", detail: str = "") -> None:
        self._append({
            "execution_id": execution_id,
            "event": "execution_finished",
            "status": status,
            "detail": detail,
        })

    def step_started(self, execution_id: str, step: str, *, detail: str = "") -> None:
        # 步骤开始时登记租约到期时刻；recover 据此判断 started 之后是否卡住
        self._append({
            "execution_id": execution_id,
            "event": "step_started",
            "step": step,
            "detail": detail,
            "lease_until": time.time() + self._lease_seconds,
        })

    def step_finished(self, execution_id: str, step: str, *, detail: str = "") -> None:
        self._append({
            "execution_id": execution_id,
            "event": "step_finished",
            "step": step,
            "detail": detail,
        })

    def step_failed(self, execution_id: str, step: str, *, error: str = "") -> None:
        self._append({
            "execution_id": execution_id,
            "event": "step_failed",
            "step": step,
            "detail": error,
        })

    def step_blocked(self, execution_id: str, step: str, *, detail: str = "") -> None:
        """步骤因审批中断（needs_approval）：既没完成也没失败，等待人工确认。"""
        self._append({
            "execution_id": execution_id,
            "event": "step_blocked",
            "step": step,
            "detail": detail,
        })

    # ---------- 重放恢复 ----------

    def _events(self, execution_id: str) -> List[Dict[str, Any]]:
        if not self._path.exists():
            return []
        events: List[Dict[str, Any]] = []
        try:
            with self._path.open("r", encoding="utf-8") as fh:
                for line in fh:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        record = json.loads(line)
                    except ValueError:
                        continue
                    if record.get("execution_id") == execution_id:
                        events.append(record)
        except OSError as exc:  # noqa: BLE001
            logger.warning("执行 journal 读取失败: {}", exc)
        return events

    def recover(self, execution_id: str) -> Dict[str, Any]:
        """重放某次编排的事件，算出每个步骤状态与可恢复点。

        步骤状态机：started → finished(done) / failed / blocked；
        若只有 started 且租约过期 → stuck（崩溃点）。execution 级状态取
        execution_finished 的 status；没有则看是否有 stuck 步骤。
        """
        events = self._events(execution_id)
        now = time.time()
        steps: Dict[str, Dict[str, Any]] = {}
        order: List[str] = []
        status = "unknown"
        actor = ""
        question = ""

        for record in events:
            event = record.get("event")
            if event == "execution_started":
                actor = record.get("actor", actor)
                question = record.get("question", question)
                status = "running"
                continue
            if event == "execution_finished":
                status = record.get("status", "done")
                continue

            step = record.get("step")
            if not step:
                continue
            if step not in steps:
                steps[step] = {"step": step, "status": "unknown", "detail": ""}
                order.append(step)
            entry = steps[step]
            entry["ts"] = record.get("ts")

            if event == "step_started":
                lease_until = record.get("lease_until", 0)
                # started 之后没有完成事件：租约过期即卡住，未过期则仍在运行
                entry["status"] = "stuck" if lease_until and now > lease_until else "running"
                entry["detail"] = record.get("detail", "")
            elif event == "step_finished":
                entry["status"] = "done"
                entry["detail"] = record.get("detail", "")
            elif event == "step_failed":
                entry["status"] = "failed"
                entry["detail"] = record.get("detail", "")
            elif event == "step_blocked":
                entry["status"] = "blocked"
                entry["detail"] = record.get("detail", "")

        completed = [s for s in order if steps[s]["status"] == "done"]
        resume_from = next(
            (s for s in order if steps[s]["status"] in ("stuck", "failed", "running")),
            None,
        )
        # 没有 execution_finished 且存在卡住步骤 → 整体判定为 stuck（可恢复）
        if status in ("running", "unknown") and any(
            steps[s]["status"] == "stuck" for s in order
        ):
            status = "stuck"

        return {
            "execution_id": execution_id,
            "status": status,
            "actor": actor,
            "question": question,
            "steps": [steps[s] for s in order],
            "completed": completed,
            "resume_from": resume_from,
            "event_count": len(events),
        }


# 全局单例：编排器与查询端点共享同一本 journal
execution_journal = ExecutionJournal()
