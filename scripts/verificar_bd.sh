#!/usr/bin/env bash
# Comprueba la administración de PostgreSQL sin imprimir contraseñas.
#
# Uso, desde la raiz de scei_qr_api en el servidor:
#   bash scripts/verificar_bd.sh
#
# Variables opcionales:
#   ENV_FILE=.env.prod
#   COMPOSE_FILE=docker-compose.prod.yml
#   DB_SERVICE=db
#   BACKUP_DIR=/home/ubuntu/backups

set -euo pipefail

ENV_FILE="${ENV_FILE:-.env.prod}"
COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
DB_SERVICE="${DB_SERVICE:-db}"

compose=(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")

run_sql() {
  "${compose[@]}" exec -T "$DB_SERVICE" sh -c \
    'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -P pager=off'
}

echo "== Contenedor de la base =="
"${compose[@]}" ps "$DB_SERVICE"

echo
echo "== Motor y conexion =="
run_sql <<'SQL'
SELECT version();
SELECT current_database() AS base, current_user AS usuario;
SQL

echo
echo "== Roles =="
run_sql <<'SQL'
\du
SQL

echo
echo "== Dueno de las tablas =="
run_sql <<'SQL'
SELECT tablename, tableowner
FROM pg_tables
WHERE schemaname = 'public'
ORDER BY tablename;
SQL

echo
echo "== La API no debe poder crear tablas (esperado: f) =="
run_sql <<'SQL'
SELECT has_schema_privilege('scei_app', 'public', 'CREATE') AS scei_app_puede_crear;
SQL

echo
echo "== Permisos de scei_app sobre Usuario =="
run_sql <<'SQL'
SELECT privilege_type
FROM information_schema.role_table_grants
WHERE grantee = 'scei_app' AND table_name = 'Usuario'
ORDER BY privilege_type;
SQL

echo
echo "== Migracion aplicada =="
run_sql <<'SQL'
SELECT version_num FROM alembic_version;
SQL

echo
echo "== Puerto publicado (no debe mostrar nada) =="
puerto="$("${compose[@]}" port "$DB_SERVICE" 5432 2>/dev/null || true)"
if [[ -n "$puerto" ]]; then
  echo "AVISO: el puerto 5432 esta publicado: $puerto"
else
  echo "OK: sin puerto publicado; solo red interna."
fi

echo
echo "== Permisos de $ENV_FILE =="
if [[ -f "$ENV_FILE" ]]; then
  stat -c '%a %U:%G %n' "$ENV_FILE" 2>/dev/null || ls -l "$ENV_FILE"
else
  echo "(no existe $ENV_FILE en este directorio)"
fi

echo
echo "== Respaldos recientes =="
BACKUP_DIR="${BACKUP_DIR:-/home/ubuntu/backups}"
if [[ -d "$BACKUP_DIR" ]]; then
  ls -lh "$BACKUP_DIR"/scei_qr_*.dump 2>/dev/null | tail -n 5 || echo "(sin respaldos)"
else
  echo "(no existe $BACKUP_DIR en este host)"
fi

echo
echo "== Fin =="
echo "Esperado: scei_admin dueno de las tablas, scei_app sin CREATE y puerto 5432 cerrado."
