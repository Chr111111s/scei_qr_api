"""HU-AD-05: el administrador puede cambiar el laboratorio de un equipo, pero no dejarlo sin uno.

El laboratorio es obligatorio desde el alta (HU-AD-04). El historial sigue al equipo: tras el
cambio, sus usos pasados aparecen en el laboratorio nuevo.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import Rol
from app.infrastructure.db.models import Equipo, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine

CLAVE = "Password123!"
EQUIPOS = "/api/v1/equipos"


@dataclass
class _Datos:
    marca: str
    equipo: int
    qr: str
    admin: dict[str, str]
    alumno: dict[str, str]


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = [
            Usuario(
                username=f"lab-{marca}-{rol.value.lower()}",
                password_hash=clave,
                full_name=f"Persona {rol.value}",
                rol=rol,
                activo=True,
            )
            for rol in (Rol.ADMIN, Rol.ALUMNO)
        ]
        equipo = Equipo(
            codigo=f"LAB-{marca}",
            nombre="Equipo",
            ubicacion="Fila A",
            laboratorio=f"Lab A {marca}",
            qr_token=f"lab-{marca}",
        )
        session.add_all([*usuarios, equipo])
        await session.commit()
        ids = [u.id for u in usuarios]
        equipo_id = equipo.id
    cab = []
    for u in usuarios:
        r = await client.post(
            "/api/v1/auth/login", json={"username": u.username, "password": CLAVE}
        )
        assert r.status_code == 200, r.text
        cab.append({"Authorization": f"Bearer {r.json()['accessToken']}"})
    try:
        yield _Datos(marca, equipo_id, f"lab-{marca}", cab[0], cab[1])
    finally:
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Uso).where(Uso.equipo_id == equipo_id))
            await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
            await session.execute(delete(Usuario).where(Usuario.id.in_(ids)))
            await session.commit()


async def _editar(client, d: _Datos, cuerpo: dict):
    return await client.patch(f"{EQUIPOS}/{d.equipo}", headers=d.admin, json=cuerpo)


async def _laboratorio(client, d: _Datos) -> str | None:
    r = await client.get(f"{EQUIPOS}/{d.equipo}", headers=d.admin)
    assert r.status_code == 200, r.text
    return r.json()["laboratorio"]


async def test_cambia_el_laboratorio_sin_espacios(client, datos: _Datos) -> None:
    r = await _editar(client, datos, {"laboratorio": f"  Lab B {datos.marca}  "})

    assert r.status_code == 200, r.text
    assert r.json()["laboratorio"] == f"Lab B {datos.marca}"
    assert await _laboratorio(client, datos) == f"Lab B {datos.marca}"


@pytest.mark.parametrize("vacio", ["", "   ", None])
async def test_no_se_puede_dejar_sin_laboratorio(client, datos: _Datos, vacio) -> None:
    r = await _editar(client, datos, {"laboratorio": vacio})

    assert r.status_code == 400, r.text
    assert "El laboratorio es obligatorio" in " ".join(r.json()["message"])
    assert await _laboratorio(client, datos) == f"Lab A {datos.marca}"


async def test_sin_laboratorio_en_el_cuerpo_no_lo_cambia(client, datos: _Datos) -> None:
    r = await _editar(client, datos, {"ubicacion": "Fila C"})

    assert r.status_code == 200, r.text
    assert r.json()["ubicacion"] == "Fila C"
    assert r.json()["laboratorio"] == f"Lab A {datos.marca}"


async def test_el_largo_se_cuenta_sin_espacios(client, datos: _Datos) -> None:
    justo = "L" * 120
    assert (await _editar(client, datos, {"laboratorio": f"  {justo}  "})).status_code == 200
    assert await _laboratorio(client, datos) == justo

    r = await _editar(client, datos, {"laboratorio": "L" * 121})
    assert r.status_code == 400, r.text
    assert await _laboratorio(client, datos) == justo


async def test_el_historial_sigue_al_equipo(client, datos: _Datos) -> None:
    uso = await client.post("/api/v1/usos", headers=datos.alumno, json={"qrToken": datos.qr})
    assert uso.status_code == 200, uso.text

    nuevo = f"Lab B {datos.marca}"
    assert (await _editar(client, datos, {"laboratorio": nuevo})).status_code == 200

    def _ids(r) -> list[int]:
        assert r.status_code == 200, r.text
        return [u["id"] for u in r.json()["items"]]

    historial = "/api/v1/usos/historial"
    en_nuevo = await client.get(historial, headers=datos.admin, params={"laboratorio": nuevo})
    en_viejo = await client.get(
        historial, headers=datos.admin, params={"laboratorio": f"Lab A {datos.marca}"}
    )
    assert _ids(en_nuevo) == [uso.json()["id"]]
    assert _ids(en_viejo) == []
    # Cambiar de laboratorio no cierra el uso en curso.
    activo = await client.get("/api/v1/usos/mis-registros", headers=datos.alumno)
    assert activo.status_code == 200, activo.text
    assert activo.json()[0]["estado"] == "ACTIVO"
