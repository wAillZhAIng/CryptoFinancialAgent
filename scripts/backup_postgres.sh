#!/usr/bin/env bash
set -euo pipefail

# Load .env variables if present
if [ -f .env ]; then
  set -a
  # shellcheck disable=SC1091
  source .env
  set +a
fi

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
DB_USER="${POSTGRES_USER:-cryptoagent}"
DB_NAME="${POSTGRES_DB:-cryptoagent}"
OUT_DIR="${OUT_DIR:-./backups}"
KEEP_DAYS="${KEEP_DAYS:-14}"

mkdir -p "$OUT_DIR"
OUT_FILE="$OUT_DIR/cryptoagent_$(date +%Y%m%d_%H%M%S).sql.gz"

if docker compose -f "$COMPOSE_FILE" ps --status running --services 2>/dev/null | grep -qx "postgres"; then
  docker compose -f "$COMPOSE_FILE" exec -T postgres pg_dump -U "$DB_USER" -d "$DB_NAME" --clean --if-exists | gzip > "$OUT_FILE"
else
  docker exec "${CONTAINER:-cryptoagent-postgres}" pg_dump -U "$DB_USER" -d "$DB_NAME" --clean --if-exists | gzip > "$OUT_FILE"
fi

find "$OUT_DIR" -name "cryptoagent_*.sql.gz" -mtime +"$KEEP_DAYS" -delete
echo "[Backup] Saved to $OUT_FILE"
