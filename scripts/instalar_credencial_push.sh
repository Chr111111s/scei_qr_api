#!/usr/bin/env bash
# Instala la credencial de Firebase (cuenta de servicio) en .env.prod.
#
# Uso, desde la raiz de scei_qr_api en el servidor:
#   bash scripts/instalar_credencial_push.sh ruta/al/service-account.json
#
# Opciones:
#   --env RUTA              Archivo de entorno (por defecto .env.prod)
#   --compose RUTA          Compose de produccion (por defecto docker-compose.prod.yml)
#   --servicio NOMBRE       Servicio de la API (por defecto api)
#   --proyecto ID           project_id esperado (por defecto sceiqr)
#   --google-services RUTA  google-services.json para comparar proyectos
#   --borrar-json           Borra el JSON al terminar
#   --sin-recrear           No recrea el contenedor
#   --sin-verificar         No ejecuta la verificacion
#   -h | --help
#
# El script nunca imprime la credencial ni la clave privada. Solo longitudes,
# project_id y client_email.

set -euo pipefail

ENV_FILE=".env.prod"
COMPOSE_FILE="docker-compose.prod.yml"
SERVICIO="api"
PROYECTO="sceiqr"
GOOGLE_SERVICES=""
BORRAR_JSON=0
RECREAR=1
VERIFICAR=1
JSON=""

uso() {
  sed -n '2,19p' "$0" | sed 's/^# \{0,1\}//'
}

die() {
  echo "ERROR: $*" >&2
  exit 1
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --env) ENV_FILE="$2"; shift 2 ;;
    --compose) COMPOSE_FILE="$2"; shift 2 ;;
    --servicio) SERVICIO="$2"; shift 2 ;;
    --proyecto) PROYECTO="$2"; shift 2 ;;
    --google-services) GOOGLE_SERVICES="$2"; shift 2 ;;
    --borrar-json) BORRAR_JSON=1; shift ;;
    --sin-recrear) RECREAR=0; shift ;;
    --sin-verificar) VERIFICAR=0; shift ;;
    -h|--help) uso; exit 0 ;;
    -*) die "opcion desconocida: $1 (usa --help)" ;;
    *)
      [[ -z "$JSON" ]] || die "sobra el argumento: $1"
      JSON="$1"
      shift
      ;;
  esac
done

[[ -n "$JSON" ]] || { uso; exit 1; }
[[ -f "$JSON" ]] || die "no existe el archivo: $JSON"
[[ -f "$ENV_FILE" ]] || die "no existe $ENV_FILE; corre este script desde la raiz de scei_qr_api"

if command -v python3 >/dev/null 2>&1; then
  PY=python3
elif command -v python >/dev/null 2>&1; then
  PY=python
else
  die "se necesita python3 o python"
fi

echo "== Validando la cuenta de servicio =="

CREDENCIAL_B64="$("$PY" - "$JSON" "$PROYECTO" "$GOOGLE_SERVICES" <<'PY'
import base64
import json
import os
import sys

ruta, esperado, google_services = sys.argv[1], sys.argv[2], sys.argv[3]

with open(ruta, "rb") as archivo:
    crudo = archivo.read()

try:
    datos = json.loads(crudo)
except Exception as exc:
    sys.exit(f"el archivo no es JSON valido: {exc}")

if datos.get("type") != "service_account":
    sys.exit("no es una cuenta de servicio (campo type distinto de service_account)")
if not datos.get("private_key") or not datos.get("client_email"):
    sys.exit("faltan private_key o client_email; no parece una clave de cuenta de servicio")

proyecto = datos.get("project_id")
if esperado and proyecto != esperado:
    sys.exit(f"el project_id es {proyecto!r}, se esperaba {esperado!r}")

if google_services:
    with open(google_services, "r", encoding="utf-8") as archivo:
        app = json.load(archivo)
    proyecto_app = app.get("project_info", {}).get("project_id")
    if proyecto_app != proyecto:
        sys.exit(
            "la app y el servidor apuntan a proyectos distintos: "
            f"google-services.json={proyecto_app!r}, cuenta de servicio={proyecto!r}"
        )
    print(f"Proyectos coinciden: {proyecto}", file=sys.stderr)

print(f"project_id: {proyecto}", file=sys.stderr)
print(f"client_email: {datos['client_email']}", file=sys.stderr)
print(base64.b64encode(crudo).decode("ascii"))
PY
)" || die "la credencial no es valida"

[[ -n "$CREDENCIAL_B64" ]] || die "no se pudo generar el base64"

echo
echo "== Respaldo de $ENV_FILE =="
RESPALDO="${ENV_FILE}.backup-$(date +%Y%m%d-%H%M%S)"
cp -p "$ENV_FILE" "$RESPALDO"
echo "Respaldo: $RESPALDO"

echo
echo "== Actualizando FIREBASE_SERVICE_ACCOUNT =="
CREDENCIAL_B64="$CREDENCIAL_B64" "$PY" - "$ENV_FILE" <<'PY'
import os
import sys

ruta = sys.argv[1]
b64 = os.environ["CREDENCIAL_B64"]

with open(ruta, "r", encoding="utf-8") as archivo:
    texto = archivo.read()

nl = "\r\n" if "\r\n" in texto else "\n"
lineas = texto.splitlines()
nueva = f"FIREBASE_SERVICE_ACCOUNT={b64}"
reemplazadas = 0
salida = []

for linea in lineas:
    if linea.startswith("FIREBASE_SERVICE_ACCOUNT="):
        if reemplazadas == 0:
            salida.append(nueva)
        reemplazadas += 1
    else:
        salida.append(linea)

if reemplazadas == 0:
    salida.append(nueva)
    print("Variable agregada al final del archivo.")
else:
    print(f"Variable actualizada ({reemplazadas} ocurrencia(s)).")

with open(ruta, "w", encoding="utf-8", newline="") as archivo:
    archivo.write(nl.join(salida) + nl)
PY

chmod 600 "$ENV_FILE" 2>/dev/null || true
echo "Listo: credencial escrita en $ENV_FILE (sin mostrarla)."

if [[ "$BORRAR_JSON" == "1" ]]; then
  if command -v shred >/dev/null 2>&1; then
    shred -u -- "$JSON" || rm -f -- "$JSON"
  else
    rm -f -- "$JSON"
  fi
  echo "JSON borrado: $JSON"
fi

if [[ "$RECREAR" != "1" && "$VERIFICAR" != "1" ]]; then
  echo
  echo "Recuerda recrear la API para que tome la variable."
  exit 0
fi

if ! command -v docker >/dev/null 2>&1; then
  echo
  echo "Docker no esta disponible; no se recrea ni verifica el contenedor."
  exit 0
fi

compose=(docker compose --env-file "$ENV_FILE" -f "$COMPOSE_FILE")

if [[ "$RECREAR" == "1" ]]; then
  echo
  echo "== Recreando el servicio $SERVICIO =="
  "${compose[@]}" up -d --force-recreate "$SERVICIO"
fi

if [[ "$VERIFICAR" == "0" ]]; then
  exit 0
fi

echo
echo "== Verificando la credencial dentro del contenedor =="

intentos=0
until "${compose[@]}" exec -T "$SERVICIO" python -c "import sys" >/dev/null 2>&1; do
  intentos=$((intentos + 1))
  if [[ "$intentos" -ge 30 ]]; then
    die "el contenedor $SERVICIO no respondio a tiempo; revisa: ${compose[*]} ps"
  fi
  sleep 2
done

"${compose[@]}" exec -T "$SERVICIO" python - <<'PY'
import base64
import json
import os

raw = os.environ.get("FIREBASE_SERVICE_ACCOUNT", "")
print(f"longitud: {len(raw)} caracteres")

if not raw:
    print("RESULTADO: la variable esta vacia.")
    raise SystemExit(1)

if raw.lstrip().startswith("{"):
    print("RESULTADO: parece JSON crudo; debe ir en base64.")
    raise SystemExit(1)

try:
    datos = json.loads(base64.b64decode(raw))
except Exception as exc:
    print(f"RESULTADO: base64/JSON invalido ({type(exc).__name__}: {exc})")
    raise SystemExit(1)

print(f"project_id: {datos.get('project_id')}")
print(f"client_email: {datos.get('client_email')}")
print("RESULTADO: credencial valida.")
PY

echo
echo "== Logs recientes de Firebase =="
"${compose[@]}" logs --since 5m "$SERVICIO" 2>&1 | grep -i firebase || echo "(sin lineas de firebase todavia)"

echo
echo "== Listo =="
echo "Debe aparecer: 'Firebase Admin inicializado: push habilitado.'"
