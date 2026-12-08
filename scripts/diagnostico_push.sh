#!/usr/bin/env bash
# Diagnostico de notificaciones push (HU-AL-09 y HU-ST-08).
#
# Uso, desde la raiz de scei_qr_api en el servidor:
#   bash scripts/diagnostico_push.sh
#
# Variables opcionales:
#   COMPOSE_FILE=docker-compose.prod.yml
#   ENV_FILE=.env.prod
#   API_SERVICE=api
#   DB_SERVICE=db
#   DB_USER=scei_admin
#   DB_NAME=scei_qr
#
# No imprime secretos: solo longitudes, project_id y si hay token.

set -euo pipefail

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
API_SERVICE="${API_SERVICE:-api}"
DB_SERVICE="${DB_SERVICE:-db}"
DB_USER="${DB_USER:-scei_admin}"
DB_NAME="${DB_NAME:-scei_qr}"

compose=(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")

echo "== Estado de los contenedores =="
"${compose[@]}" ps

echo
echo "== Variable FIREBASE_SERVICE_ACCOUNT dentro de la API =="
"${compose[@]}" exec -T "$API_SERVICE" python - <<'PY'
import os

raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "")
print(f"longitud: {len(raw)} caracteres")
print(f"inicio: {raw[:12]!r}")
if not raw:
    print("RESULTADO: falta la credencial.")
PY

echo
echo "== Validacion de la credencial =="
"${compose[@]}" exec -T "$API_SERVICE" python - <<'PY'
import base64
import json
import os

raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "")
if not raw:
    print("RESULTADO: vacia; no se puede validar.")
    raise SystemExit(0)

if raw.lstrip().startswith("{"):
    print("RESULTADO: parece JSON crudo; debe ir en base64.")
    raise SystemExit(0)

try:
    datos = json.loads(base64.b64decode(raw))
except Exception as exc:
    print(f"RESULTADO: base64/JSON invalido ({type(exc).__name__}: {exc})")
    raise SystemExit(0)

print("RESULTADO: credencial valida.")
print("project_id:", datos.get("project_id"))
print("client_email:", datos.get("client_email"))
PY

echo
echo "== firebase-admin instalado =="
"${compose[@]}" exec -T "$API_SERVICE" python -c \
  "import firebase_admin; print('firebase-admin', firebase_admin.__version__)"

echo
echo "== Logs recientes de Firebase/push =="
"${compose[@]}" logs --since 30m "$API_SERVICE" 2>&1 | grep -iE "firebase|push" || echo "(sin lineas)"

echo
echo "== Usuarios y tokens (sin mostrar el token) =="
"${compose[@]}" exec -T "$DB_SERVICE" psql -U "$DB_USER" -d "$DB_NAME" -c \
  'SELECT username, rol, activo, ("fcmToken" IS NOT NULL) AS tiene_token, length("fcmToken") AS token_len FROM "Usuario" ORDER BY rol, username;'

echo
echo "== Fin del diagnostico =="
echo "Revisa: credencial valida, 'Firebase Admin inicializado: push habilitado.' y"
echo "que las cuentas SOPORTE activas tengan tiene_token = t."
