#!/usr/bin/env bash
# Smart Academic Advisor — simple database backup (v14)
#
# Usage:
#   ./scripts/backup.sh
#
# - If DATABASE_URL points to PostgreSQL: pg_dump -> backups/advisor-<time>.sql
# - Otherwise (local SQLite dev): copies instance/database.db -> backups/
#
# Inside docker-compose, run it through the db container instead:
#   docker compose exec -T db pg_dump -U advisor advisor > backups/advisor-$(date +%F-%H%M).sql
#
# Restore: see DEPLOY.md (قسم النسخ الاحتياطي).
set -euo pipefail

cd "$(dirname "$0")/.."
mkdir -p backups
TS="$(date +%Y%m%d-%H%M%S)"

if [[ "${DATABASE_URL:-}" == postgres* ]]; then
  OUT="backups/advisor-${TS}.sql"
  pg_dump "$DATABASE_URL" > "$OUT"
  echo "PostgreSQL backup written: $OUT"
else
  DB_FILE="${SQLITE_PATH:-instance/database.db}"
  OUT="backups/advisor-${TS}.db"
  cp "$DB_FILE" "$OUT"
  echo "SQLite backup written: $OUT (from $DB_FILE)"
fi
