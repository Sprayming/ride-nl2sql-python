#!/usr/bin/env bash
# 数据中台 MySQL 每日备份：单事务一致性导出 + 保留最近 N 天。
# 用法：scripts/backup_mysql.sh
# 定时：0 2 * * * /path/to/ecom-nl2sql-python/scripts/backup_mysql.sh >> /tmp/ecom_backup.log 2>&1
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
OUT="${BACKUP_DIR:-$ROOT/backups}"
# 数据中台 MySQL 库名：优先 MYSQL_DATABASE，其次 .env 里导出的 DB_NAME，默认 ecom_platform
DB="${MYSQL_DATABASE:-${DB_NAME:-ecom_platform}}"
KEEP_DAYS="${KEEP_DAYS:-7}"

MYSQLDUMP="${MYSQLDUMP:-}"
if [ -z "$MYSQLDUMP" ]; then
  if command -v mysqldump >/dev/null 2>&1; then
    MYSQLDUMP="$(command -v mysqldump)"
  else
    MYSQLDUMP="$HOME/.local/opt/mysql/bin/mysqldump"
  fi
fi

CONN=()
if [ -n "${MYSQL_SOCKET:-}" ]; then
  CONN+=(--socket="$MYSQL_SOCKET")
else
  CONN+=(-h "${MYSQL_HOST:-127.0.0.1}" -P "${MYSQL_PORT:-3306}" -u "${MYSQL_USER:-root}")
fi

mkdir -p "$OUT"
STAMP="$(date +%Y%m%d_%H%M%S)"
FILE="$OUT/${DB}_${STAMP}.sql.gz"

"$MYSQLDUMP" "${CONN[@]}" \
  --single-transaction --source-data=2 --routines --triggers --events \
  "$DB" | gzip > "$FILE"

echo "[$(date '+%F %T')] backup ok: $FILE ($(du -h "$FILE" | cut -f1))"
find "$OUT" -name "${DB}_*.sql.gz" -mtime +"$KEEP_DAYS" -delete
echo "[$(date '+%F %T')] cleaned backups older than ${KEEP_DAYS}d"
