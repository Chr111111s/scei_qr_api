#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

BACKUP_DIR="${BACKUP_DIR:-/home/ubuntu/backups}"
COMPOSE_FILE="${COMPOSE_FILE:-$PROJECT_DIR/docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-$PROJECT_DIR/.env.prod}"
DB_USER="${DB_USER:-postgres}"

backup_file="${1:-}"
if [ -z "$backup_file" ]; then
  backup_file="$(ls -1t "$BACKUP_DIR"/scei_qr_*.dump 2>/dev/null | head -n 1 || true)"
fi

if [ -z "$backup_file" ] || [ ! -f "$backup_file" ]; then
  echo "No se encontró un respaldo en $BACKUP_DIR" >&2
  exit 1
fi

test_db="scei_qr_restore_test_$(date -u +%Y%m%d%H%M%S)"
compose=(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")

echo "Restaurando $backup_file en la BD temporal $test_db"
"${compose[@]}" exec -T db psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE \"$test_db\";"

cleanup() {
  "${compose[@]}" exec -T db psql -U "$DB_USER" -d postgres \
    -c "DROP DATABASE IF EXISTS \"$test_db\";" >/dev/null 2>&1 || true
}
trap cleanup EXIT

"${compose[@]}" exec -T db pg_restore -U "$DB_USER" -d "$test_db" --no-owner < "$backup_file"

"${compose[@]}" exec -T db psql -U "$DB_USER" -d "$test_db" -v ON_ERROR_STOP=1 \
  -c 'SELECT count(*) AS usuarios FROM "Usuario";'

echo "Restauración de prueba OK"
