#!/bin/sh
set -e

# En producción las migraciones corren en un servicio aparte con el rol
# scei_admin (`docker compose ... run migrate`). En desarrollo se mantiene el
# comportamiento de aplicar Alembic al arrancar.
if [ "${APP_ENV:-development}" != "production" ]; then
  alembic upgrade head
fi

if [ "${SEED_ON_START:-false}" = "true" ]; then
  python -m app.seed
fi

exec uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-3000}" \
  --proxy-headers --forwarded-allow-ips="*" --no-access-log
