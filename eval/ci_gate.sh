#!/usr/bin/env bash
# 全 Agent 门禁：默认不调用真实模型，live 与 HTTP E2E 分离启用。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "[1/4] 全量 pytest"
./.venv/bin/python -m pytest -q

echo "[2/4] 确定性全 Agent 门禁"
./.venv/bin/python eval/run_eval.py --enforce

if [[ "${WITH_LLM:-0}" == "1" ]]; then
  echo "[3/4] 真实模型全 Agent 门禁"
  ./.venv/bin/python eval/run_eval.py --live --enforce
else
  echo "[3/4] 跳过 live 评测（设置 WITH_LLM=1 启用）"
fi

if [[ "${WITH_LLM_E2E:-0}" == "1" ]]; then
  echo "[4/4] NL2SQL HTTP E2E 门禁"
  ./.venv/bin/python eval/nl2sql/run_e2e_eval.py --enforce
else
  echo "[4/4] 跳过 HTTP E2E（设置 WITH_LLM_E2E=1 启用，需先启动服务）"
fi
