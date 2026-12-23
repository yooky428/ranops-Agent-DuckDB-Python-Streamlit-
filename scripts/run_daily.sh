#!/usr/bin/env bash
# Linux cron 每日入口：幂等处理单个业务日，使用 flock 防止并发重入，保留 ranops 退出码。
# 用法：scripts/run_daily.sh [YYYY-MM-DD]
#   未提供日期时使用环境变量 RANOPS_DATE；仍为空则取 UTC 昨日。
set -uo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ -x "$ROOT/.venv/bin/ranops" ]]; then
  RANOPS_BIN="$ROOT/.venv/bin/ranops"
else
  RANOPS_BIN="${RANOPS_BIN:-ranops}"
fi

DATE="${1:-${RANOPS_DATE:-$(date -u -d 'yesterday' +%F)}}"
mkdir -p logs

LOCK_FILE="${RANOPS_LOCK_FILE:-/tmp/ranops_daily.lock}"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "$(date -u +%FT%TZ) date=$DATE skipped: another ranops run holds $LOCK_FILE" | tee -a logs/cron_history.log >&2
  exit 75
fi

echo "$(date -u +%FT%TZ) date=$DATE start" >> logs/cron_history.log
"$RANOPS_BIN" run --date "$DATE" >> logs/cron_daily.log 2>&1
rc=$?
echo "$(date -u +%FT%TZ) date=$DATE rc=$rc" >> logs/cron_history.log
exit "$rc"
