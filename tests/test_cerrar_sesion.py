"""HU-GEN-02: cerrar sesión invalida el token; las rutas protegidas dejan de servir.

También HU-GEN-01: ninguna ruta de la API (salvo login y health) responde sin un token
vigente de una cuenta activa.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import time_ns

import jwt
import pytest
from sqlalchemy import delete, select

from app.core.config import settings
from app.core.security import create_access_token, hash_password
from app.domain.enums import Rol
from app.infrastructure.db.models import Usuario
from app.infrastructure.db.session import SessionLocal, engine
from app.main import app

CLAVE = "Password123!"
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
# Las únicas rutas que no piden sesión.
PUBLICAS = {("GET", "/api/v1/health"), ("POST", "/api/v1/auth/login")}


def _rutas() -> list[tuple[str, str]]:
    rutas = []
    for ruta, operaciones in app.openapi()["paths"].items():
        for metodo in operaciones:
            rutas.append((metodo.upper(), ruta))
    return rutas


def _protegidas() -> list[tuple[str, str]]:
    return [r for r in _rutas() if r not in PUBLICAS]


def _concreta(ruta: str) -> str:
    """Rellena los parámetros de ruta con valores válidos en forma."""
    return re.sub(r"\{[^}]+\}", "1", ruta)


@dataclass
class _Cuentas:
    ids: dict[str, int]
    nombres: dict[str, str]


@pytest.fixture
async def cuentas(client) -> AsyncIterator[_Cuentas]:
    """Cuentas propias de cada prueba: cerrar sesión no afecta a las demás pruebas."""
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    perfiles = {
        "alumno": (Rol.ALUMNO, True),
        "otro": (Rol.ALUMNO, True),
        "soporte": (Rol.SOPORTE, True),
        "admin": (Rol.ADMIN, True),
        "baja": (Rol.ALUMNO, False),
    }
    async with SessionLocal() as session:
        filas = {
            nombre: Usuario(
                username=f"gen02-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=activo,
            )
            for nombre, (rol, activo) in perfiles.items()
        }
        session.add_all(filas.values())
        await session.commit()
        datos = _Cuentas(
            ids={n: f.id for n, f in filas.items()},
            nombres={n: f.username for n, f in filas.items()},
        )
    yield datos
    async with SessionLocal() as session:
        await session.execute(delete(Usuario).where(Usuario.id.in_(datos.ids.values())))
        await session.commit()


async def _entrar(client, cuentas: _Cuentas, nombre: str) -> str:
    response = await client.post(
        LOGIN, json={"username": cuentas.nombres[nombre], "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return response.json()["accessToken"]


def _cab(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _version(user_id: int) -> int:
    async with SessionLocal() as session:
        return (
            await session.execute(select(Usuario.sesion_version).where(Usuario.id == user_id))
        ).scalar_one()


def _firmar(**payload) -> str:
    return jwt.encode(payload, settings.jwt_secret, algorithm="HS256")


def _payload(user_id: int, username: str, **cambios) -> dict:
    ahora = datetime.now(UTC)
    base = {
        "sub": user_id,
        "username": username,
        "role": "ALUMNO",
        "ver": 0,
        "iat": ahora,
        "exp": ahora + timedelta(hours=1),
    }
    base.update(cambios)
    return {k: v for k, v in base.items() if v is not None}


async def _mis_registros(client, token: str):
    return await client.get("/api/v1/usos/mis-registros", headers=_cab(token))


# --- Cerrar sesión ------------------------------------------------------------------


async def test_cerrar_sesion_invalida_el_token(client, cuentas):
    token = await _entrar(client, cuentas, "alumno")
    assert (await _mis_registros(client, token)).status_code == 200

    response = await client.post(LOGOUT, headers=_cab(token))
    assert response.status_code == 200
    assert response.json() == {"message": "Sesión cerrada"}

    rechazo = await _mis_registros(client, token)
    assert rechazo.status_code == 401
    assert rechazo.json()["message"] == "Unauthorized"
    # Repetir el cierre con el mismo token ya no tiene efecto.
    assert (await client.post(LOGOUT, headers=_cab(token))).status_code == 401
    assert await _version(cuentas.ids["alumno"]) == 1


async def test_cierra_la_sesion_en_todos_los_telefonos_de_la_cuenta(client, cuentas):
    telefono_a = await _entrar(client, cuentas, "alumno")
    telefono_b = await _entrar(client, cuentas, "alumno")
    otra_cuenta = await _entrar(client, cuentas, "otro")

    assert (await client.post(LOGOUT, headers=_cab(telefono_a))).status_code == 200

    assert (await _mis_registros(client, telefono_a)).status_code == 401
    assert (await _mis_registros(client, telefono_b)).status_code == 401
    # Las demás cuentas no se ven afectadas.
    assert (await _mis_registros(client, otra_cuenta)).status_code == 200
    assert await _version(cuentas.ids["otro"]) == 0


async def test_despues_de_cerrar_se_puede_iniciar_sesion_otra_vez(client, cuentas):
    viejo = await _entrar(client, cuentas, "alumno")
    await client.post(LOGOUT, headers=_cab(viejo))

    nuevo = await _entrar(client, cuentas, "alumno")
    assert nuevo != viejo
    assert (await _mis_registros(client, nuevo)).status_code == 200
    assert (await _mis_registros(client, viejo)).status_code == 401
    # El token nuevo lleva la versión vigente.
    assert jwt.decode(nuevo, options={"verify_signature": False})["ver"] == 1


async def test_cerrar_sesion_deja_de_enviar_notificaciones(client, cuentas):
    token = await _entrar(client, cuentas, "alumno")
    registro = await client.post(
        "/api/v1/notificaciones/token", headers=_cab(token), json={"token": "tel-gen02"}
    )
    assert registro.status_code == 201
    await client.post(LOGOUT, headers=_cab(token))
    async with SessionLocal() as session:
        fila = await session.get(Usuario, cuentas.ids["alumno"])
        assert fila is not None
        assert fila.fcm_token is None


@pytest.mark.parametrize(
    ("caso", "cambios"),
    [
        ("sin versión", {"ver": None}),
        ("versión vieja", {"ver": -1}),
        ("versión futura", {"ver": 5}),
        ("versión como texto", {"ver": "0"}),
        ("versión booleana", {"ver": False}),
        ("vencido", {"exp": datetime.now(UTC) - timedelta(seconds=1)}),
    ],
)
async def test_tokens_que_no_sirven(client, cuentas, caso, cambios):
    token = _firmar(**_payload(cuentas.ids["alumno"], cuentas.nombres["alumno"], **cambios))
    assert (await _mis_registros(client, token)).status_code == 401, caso


async def test_token_con_la_version_vigente_si_sirve(client, cuentas):
    token = _firmar(**_payload(cuentas.ids["alumno"], cuentas.nombres["alumno"]))
    assert (await _mis_registros(client, token)).status_code == 200


def test_el_token_lleva_la_version():
    token, _ = create_access_token(user_id=1, username="a", role="ALUMNO", version=7)
    assert jwt.decode(token, options={"verify_signature": False})["ver"] == 7


# --- Rutas protegidas (HU-GEN-01 / HU-GEN-02) ----------------------------------------


def test_solo_login_y_health_son_publicas():
    """Si se agrega una ruta sin protección, esta prueba falla."""
    sin_seguridad = {
        (metodo.upper(), ruta)
        for ruta, operaciones in app.openapi()["paths"].items()
        for metodo, operacion in operaciones.items()
        if not operacion.get("security")
    }
    assert sin_seguridad == PUBLICAS
    assert len(_protegidas()) >= 30


async def _rechazos(client, cabeceras: dict[str, str]) -> list[str]:
    """Rutas que NO respondieron 401 con el cuerpo esperado."""
    fallas = []
    for metodo, ruta in _protegidas():
        response = await client.request(metodo, _concreta(ruta), headers=cabeceras)
        cuerpo = response.json() if response.content else {}
        if response.status_code != 401 or cuerpo.get("message") != "Unauthorized":
            fallas.append(f"{metodo} {ruta} -> {response.status_code} {cuerpo}")
    return fallas


async def test_rutas_protegidas_sin_token(client):
    assert await _rechazos(client, {}) == []


async def test_rutas_protegidas_con_token_invalido(client):
    assert await _rechazos(client, _cab("no-es-un-jwt")) == []
    assert await _rechazos(client, {"Authorization": "Basic abc"}) == []


async def test_rutas_protegidas_tras_cerrar_sesion(client, cuentas):
    for nombre in ("alumno", "soporte", "admin"):
        token = await _entrar(client, cuentas, nombre)
        assert (await client.post(LOGOUT, headers=_cab(token))).status_code == 200
        assert await _rechazos(client, _cab(token)) == [], nombre


async def test_rutas_protegidas_con_token_vencido(client, cuentas):
    vencido = _firmar(
        **_payload(
            cuentas.ids["admin"],
            cuentas.nombres["admin"],
            role="ADMIN",
            exp=datetime.now(UTC) - timedelta(minutes=1),
        )
    )
    assert await _rechazos(client, _cab(vencido)) == []


async def test_rutas_protegidas_con_cuenta_dada_de_baja(client, cuentas):
    token = _firmar(**_payload(cuentas.ids["baja"], cuentas.nombres["baja"]))
    assert await _rechazos(client, _cab(token)) == []


async def test_rutas_protegidas_con_firma_ajena(client, cuentas):
    ajeno = jwt.encode(
        _payload(cuentas.ids["admin"], cuentas.nombres["admin"], role="ADMIN"),
        "otro-secreto-de-al-menos-32-bytes-para-hs256",
        algorithm="HS256",
    )
    assert await _rechazos(client, _cab(ajeno)) == []
