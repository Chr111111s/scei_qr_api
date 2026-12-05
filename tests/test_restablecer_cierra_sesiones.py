"""HU-AD-03: restablecer la contraseña cierra todas las sesiones de la cuenta.

Quien entró con la contraseña anterior no sigue dentro: sus tokens reciben 401 (como al cerrar
sesión, HU-GEN-02) y no se le envían más avisos hasta que vuelva a iniciar sesión.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import Rol
from app.infrastructure.db.models import Usuario
from app.infrastructure.db.session import SessionLocal, engine

CLAVE = "Password123!"
NUEVA = "OtraClave456!"
LOGIN = "/api/v1/auth/login"
USUARIOS = "/api/v1/usuarios"
# Solo admin: un token vigente de otro rol recibe 403, uno que ya no sirve recibe 401.
PROTEGIDA = "/api/v1/equipos"


@dataclass
class _Cuentas:
    ids: dict[str, int]
    nombres: dict[str, str]
    admin: dict[str, str]


@pytest.fixture
async def cuentas(client) -> AsyncIterator[_Cuentas]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    perfiles = {"tecnico": Rol.SOPORTE, "alumno": Rol.ALUMNO, "admin": Rol.ADMIN}
    async with SessionLocal() as session:
        filas = {
            nombre: Usuario(
                username=f"rcs-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                correo=f"rcs-{marca}-{nombre}@uni.mx" if rol == Rol.SOPORTE else None,
                rol=rol,
                activo=True,
                fcm_token=f"tok-{marca}-{nombre}",
            )
            for nombre, rol in perfiles.items()
        }
        session.add_all(filas.values())
        await session.commit()
        ids = {n: f.id for n, f in filas.items()}
        nombres = {n: f.username for n, f in filas.items()}
    r = await client.post(LOGIN, json={"username": nombres["admin"], "password": CLAVE})
    assert r.status_code == 200, r.text
    try:
        yield _Cuentas(ids, nombres, {"Authorization": f"Bearer {r.json()['accessToken']}"})
    finally:
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
            await session.commit()


async def _entrar(client, cuentas: _Cuentas, nombre: str, clave: str = CLAVE) -> dict[str, str]:
    r = await client.post(LOGIN, json={"username": cuentas.nombres[nombre], "password": clave})
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['accessToken']}"}


async def _editar(client, cuentas: _Cuentas, nombre: str, cuerpo: dict):
    r = await client.patch(f"{USUARIOS}/{cuentas.ids[nombre]}", headers=cuentas.admin, json=cuerpo)
    assert r.status_code == 200, r.text
    return r


async def _fila(cuentas: _Cuentas, nombre: str) -> Usuario:
    await engine.dispose()
    async with SessionLocal() as session:
        return await session.get(Usuario, cuentas.ids[nombre])


async def _sirve(client, cabecera: dict[str, str]) -> bool:
    r = await client.get(PROTEGIDA, headers=cabecera)
    assert r.status_code in (200, 401, 403), r.text
    return r.status_code != 401


@pytest.mark.parametrize("nombre", ["tecnico", "alumno"])
async def test_la_contrasena_nueva_cierra_las_sesiones(client, cuentas, nombre) -> None:
    telefono_1 = await _entrar(client, cuentas, nombre)
    telefono_2 = await _entrar(client, cuentas, nombre)
    antes = (await _fila(cuentas, nombre)).sesion_version

    await _editar(client, cuentas, nombre, {"password": NUEVA})

    assert not await _sirve(client, telefono_1)
    assert not await _sirve(client, telefono_2)
    fila = await _fila(cuentas, nombre)
    assert fila.sesion_version == antes + 1
    assert fila.fcm_token is None
    # Con la contraseña anterior ya no entra; con la nueva sí, y ese token sirve.
    r = await client.post(LOGIN, json={"username": cuentas.nombres[nombre], "password": CLAVE})
    assert r.status_code == 401
    assert await _sirve(client, await _entrar(client, cuentas, nombre, NUEVA))


async def test_editar_sin_contrasena_no_cierra_sesiones(client, cuentas) -> None:
    sesion = await _entrar(client, cuentas, "tecnico")
    antes = await _fila(cuentas, "tecnico")

    await _editar(client, cuentas, "tecnico", {"fullName": "Técnico Renombrado"})

    assert await _sirve(client, sesion)
    despues = await _fila(cuentas, "tecnico")
    assert despues.sesion_version == antes.sesion_version
    assert despues.fcm_token == antes.fcm_token


async def test_la_misma_contrasena_tambien_cierra(client, cuentas) -> None:
    sesion = await _entrar(client, cuentas, "tecnico")

    await _editar(client, cuentas, "tecnico", {"password": CLAVE})

    assert not await _sirve(client, sesion)
    assert await _sirve(client, await _entrar(client, cuentas, "tecnico"))


async def test_cierra_tambien_al_dar_de_baja_al_tecnico(client, cuentas) -> None:
    """La baja de un técnico va por otro camino (libera sus incidencias, HU-AD-03)."""
    antes = (await _fila(cuentas, "tecnico")).sesion_version

    await _editar(client, cuentas, "tecnico", {"password": NUEVA, "activo": False})

    fila = await _fila(cuentas, "tecnico")
    assert fila.sesion_version == antes + 1
    assert fila.fcm_token is None
    assert not fila.activo


async def test_cierra_tambien_al_dar_de_baja_al_alumno(client, cuentas) -> None:
    """La baja de un alumno va por otro camino (cierra su uso activo, HU-AL-04)."""
    antes = (await _fila(cuentas, "alumno")).sesion_version

    await _editar(client, cuentas, "alumno", {"password": NUEVA, "activo": False})

    fila = await _fila(cuentas, "alumno")
    assert fila.sesion_version == antes + 1
    assert fila.fcm_token is None


async def test_no_cierra_las_sesiones_de_otras_cuentas(client, cuentas) -> None:
    alumno = await _entrar(client, cuentas, "alumno")

    await _editar(client, cuentas, "tecnico", {"password": NUEVA})

    assert await _sirve(client, alumno)
    assert await _sirve(client, cuentas.admin)
    assert (await _fila(cuentas, "alumno")).fcm_token is not None
