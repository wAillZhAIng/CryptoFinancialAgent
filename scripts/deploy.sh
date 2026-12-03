#!/usr/bin/env bash
set -euo pipefail

DEPLOY_DIR="${1:-/opt/cryptoagent}"
COMPOSE_FILE="docker-compose.prod.yml"

echo "==> [1/6] Entering deploy directory: $DEPLOY_DIR"
cd "$DEPLOY_DIR"

if [ ! -f .env ]; then
  echo "ERROR: $DEPLOY_DIR/.env not found! Copy .env.example to .env and configure it first."
  exit 1
fi

echo "==> [2/6] Pre-deploy PostgreSQL safety backup (if running)"
if docker compose -f "$COMPOSE_FILE" ps --status running --services 2>/dev/null | grep -qx "postgres"; then
  bash scripts/backup_postgres.sh || echo "WARNING: Pre-deploy backup skipped"
fi

echo "==> [3/6] Pulling latest main branch from GitHub"
git fetch origin main
git reset --hard origin/main
chmod +x scripts/backup_postgres.sh scripts/deploy.sh

echo "==> [4/6] Building production Docker images (app + worker)"
docker compose -f "$COMPOSE_FILE" build app worker

echo "==> [5/6] Ensuring DB/Redis are up & running Alembic migrations"
docker compose -f "$COMPOSE_FILE" up -d postgres redis
docker compose -f "$COMPOSE_FILE" run --rm --no-deps app uv run alembic upgrade head

echo "==> [6/6] Restarting production services & verifying health"
docker compose -f "$COMPOSE_FILE" up -d --remove-orphans

HEALTH_OK=0
for i in $(seq 1 15); do
  if docker compose -f "$COMPOSE_FILE" exec -T app \
    uv run python -c "import urllib.request; r = urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=3); assert r.status == 200"; then
    HEALTH_OK=1
    break
  fi
  echo "Waiting for app health check ($i/15)..."
  sleep 2
done

if [ "$HEALTH_OK" -ne 1 ]; then
  echo "ERROR: Health check failed! Recent app logs:"
  docker compose -f "$COMPOSE_FILE" logs --tail=80 app
  exit 1
fi

echo "==> Cleaning up dangling Docker images"
docker image prune -f >/dev/null 2>&1 || true

echo "==> Deployment succeeded! Current service status:"
docker compose -f "$COMPOSE_FILE" ps
