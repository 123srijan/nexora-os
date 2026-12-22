#!/usr/bin/env bash
# NEXORA OS v5.0 Automated Database Backup (PostgreSQL & SQLite)
set -euo pipefail
STAMP=$(date -u +"%Y%m%d_%H%M%S")
BACKUP_DIR="${BACKUP_DIR:-/opt/nexora/backups}"
mkdir -p "$BACKUP_DIR"

if [[ "${DATABASE_URL:-}" == postgres* ]]; then
  OUT="$BACKUP_DIR/nexora_pg_${STAMP}.sql.gz"
  docker compose -f infra/docker-compose.yml exec -T postgres pg_dump -U "${POSTGRES_USER:-nexora}" "${POSTGRES_DB:-nexora_os}" | gzip > "$OUT"
  echo "PostgreSQL backup created: $OUT"
else
  DB_FILE="${NEXORA_DB_PATH:-backend/nexora_os.db}"
  OUT="$BACKUP_DIR/nexora_sqlite_${STAMP}.db"
  sqlite3 "$DB_FILE" ".backup '$OUT'"
  echo "SQLite backup created: $OUT"
fi

# Retain last 14 backups
ls -1t "$BACKUP_DIR"/nexora_* 2>/dev/null | tail -n +15 | xargs -r rm -f
