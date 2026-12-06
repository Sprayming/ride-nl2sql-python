#!/usr/bin/env bash
# 评测回归门禁：确定性测试 + 数仓 gold/语义评测；可选 HTTP E2E。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

echo "[1/3] pytest"
./.venv/bin/python -m pytest -q

echo "[2/3] gold + semantic gate"
./.venv/bin/python eval/nl2sql/run_eval.py --enforce

if [[ "${WITH_LLM_E2E:-0}" == "1" ]]; then
  echo "[3/3] HTTP E2E gate"
  ./.venv/bin/python eval/nl2sql/run_e2e_eval.py --enforce
else
  echo "[3/3] 跳过 HTTP E2E（设置 WITH_LLM_E2E=1 启用，需先启动服务）"
fi
