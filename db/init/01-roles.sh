#!/bin/sh
set -e

# Crea los roles de base de datos en la primera inicialización del volumen.
#
#   scei_admin -> dueño del esquema y de las migraciones Alembic (DDL).
#   scei_app   -> rol usado por la API (solo SELECT/INSERT/UPDATE/DELETE).
#
# Los permisos por defecto se aplican a las tablas que cree Alembic ejecutando
# como scei_admin, así la API nunca necesita DDL.

psql -v ON_ERROR_STOP=1 \
  --username "$POSTGRES_USER" \
  --dbname "$POSTGRES_DB" \
  --set=admin_password="$SCEI_ADMIN_PASSWORD" \
  --set=app_password="$SCEI_APP_PASSWORD" <<'SQL'
\set ON_ERROR_STOP on

SELECT format(
  'CREATE ROLE scei_admin LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE',
  :'admin_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scei_admin')
\gexec

SELECT format(
  'CREATE ROLE scei_app LOGIN PASSWORD %L NOSUPERUSER NOCREATEDB NOCREATEROLE',
  :'app_password'
)
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'scei_app')
\gexec

ALTER ROLE scei_admin NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER ROLE scei_app NOSUPERUSER NOCREATEDB NOCREATEROLE;

ALTER DATABASE :"DBNAME" OWNER TO scei_admin;
ALTER SCHEMA public OWNER TO scei_admin;

GRANT CONNECT ON DATABASE :"DBNAME" TO scei_app;
GRANT USAGE ON SCHEMA public TO scei_app;
REVOKE CREATE ON SCHEMA public FROM scei_app;

ALTER DEFAULT PRIVILEGES FOR ROLE scei_admin IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO scei_app;
ALTER DEFAULT PRIVILEGES FOR ROLE scei_admin IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO scei_app;
ALTER DEFAULT PRIVILEGES FOR ROLE scei_admin IN SCHEMA public
  GRANT USAGE ON TYPES TO scei_app;
SQL
