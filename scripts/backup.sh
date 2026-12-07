#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

BACKUP_DIR="${BACKUP_DIR:-/home/ubuntu/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-7}"
COMPOSE_FILE="${COMPOSE_FILE:-$PROJECT_DIR/docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-$PROJECT_DIR/.env.prod}"
DB_NAME="${DB_NAME:-scei_qr}"
DB_USER="${DB_USER:-scei_admin}"

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
file="$BACKUP_DIR/scei_qr_${timestamp}.dump"

echo "[$(date -u +%FT%TZ)] Creando respaldo en $file"
docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE" exec -T db \
  pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "$file"

if [ ! -s "$file" ]; then
  echo "ERROR: el respaldo quedó vacío" >&2
  rm -f "$file"
  exit 1
fi

find "$BACKUP_DIR" -type f -name 'scei_qr_*.dump' -mtime +"$RETENTION_DAYS" -delete

echo "[$(date -u +%FT%TZ)] Respaldo OK: $(du -h "$file" | cut -f1)"
