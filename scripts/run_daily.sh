#!/usr/bin/env bash
# RanInsight 每日定时流水线包装脚本（flock 防止重入；日志由应用 logging 写入 logs/raninsight.log，cron 追加 logs/cron.log）
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

LOG_DIR="$ROOT/logs"
LOCK_FILE="$LOG_DIR/.run_daily.lock"
mkdir -p "$LOG_DIR" "$ROOT/reports" "$ROOT/data"

if [ -x "$ROOT/.venv/bin/python" ]; then
  PY="${RANINSIGHT_PYTHON:-$ROOT/.venv/bin/python}"
else
  PY="${RANINSIGHT_PYTHON:-python3}"
fi
export PYTHONPATH="$ROOT/src${PYTHONPATH:+:$PYTHONPATH}"
export RANINSIGHT_ROOT="$ROOT"

exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "$(date -Is) [run_daily] 已有流水线在运行，跳过本次调度"
  exit 0
fi

REPORT_DATE="${1:-${RANINSIGHT_REPORT_DATE:-}}"
ts() { date -Is; }

echo "$(ts) [run_daily] 开始，root=$ROOT，python=$PY，report_date=${REPORT_DATE:-manifest 默认}"

# 首次运行或强制重新生成时合成原始数据；日常运行若已有原始落盘数据则直接进入流水线
if [ ! -f "$ROOT/data/raw/manifest.json" ] || [ "${RANINSIGHT_REGENERATE:-0}" = "1" ]; then
  echo "$(ts) [run_daily] 生成合成原始数据"
  "$PY" -m raninsight.cli generate-data
fi

if [ -n "$REPORT_DATE" ]; then
  "$PY" -m raninsight.cli run --report-date "$REPORT_DATE"
else
  "$PY" -m raninsight.cli run
fi

echo "$(ts) [run_daily] 完成：日志 $LOG_DIR/raninsight.log"
