"""HU-AD-05: los filtros de la lista de equipos buscan lo escrito tal cual.

`%` y `_` no son comodines: escribir `_` no debe devolver todos los equipos.
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time_ns

import pytest
from sqlalchemy import delete

from app.infrastructure.db.models import Equipo
from app.infrastructure.db.session import SessionLocal, engine

EQUIPOS = "/api/v1/equipos"


@dataclass
class _Datos:
    marca: str
    cab: dict[str, str]


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    filas = [
        # (código, laboratorio, ubicación)
        (f"FE{marca}-A1", f"Lab_1 {marca}", f"Fila_A {marca}"),
        (f"FE{marca}-B1", f"LabX1 {marca}", f"FilaXA {marca}"),
        (f"FE{marca}-C%", f"Lab 100% {marca}", f"Mesa {marca}"),
        (f"FE{marca}-D1", f"Lab 1000 {marca}", f"Mesa {marca}"),
    ]
    async with SessionLocal() as session:
        equipos = [
            Equipo(
                codigo=codigo,
                nombre=codigo,
                ubicacion=ubicacion,
                laboratorio=laboratorio,
                qr_token=f"fe-{codigo}",
            )
            for codigo, laboratorio, ubicacion in filas
        ]
        session.add_all(equipos)
        await session.commit()
        ids = [e.id for e in equipos]
    login = await client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "Password123!"}
    )
    assert login.status_code == 200, login.text
    try:
        yield _Datos(marca, {"Authorization": f"Bearer {login.json()['accessToken']}"})
    finally:
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Equipo).where(Equipo.id.in_(ids)))
            await session.commit()


async def _codigos(client, d: _Datos, **filtros: str) -> list[str]:
    r = await client.get(EQUIPOS, headers=d.cab, params=filtros)
    assert r.status_code == 200, r.text
    return [e["codigo"] for e in r.json() if d.marca in e["codigo"]]


async def test_guion_bajo_en_laboratorio_no_es_comodin(client, datos: _Datos) -> None:
    assert await _codigos(client, datos, laboratorio="Lab_1") == [f"FE{datos.marca}-A1"]


async def test_porcentaje_en_laboratorio_no_es_comodin(client, datos: _Datos) -> None:
    assert await _codigos(client, datos, laboratorio="100%") == [f"FE{datos.marca}-C%"]


async def test_guion_bajo_en_ubicacion_no_es_comodin(client, datos: _Datos) -> None:
    assert await _codigos(client, datos, ubicacion="Fila_A") == [f"FE{datos.marca}-A1"]


async def test_comodines_en_la_busqueda_por_codigo(client, datos: _Datos) -> None:
    assert await _codigos(client, datos, q=f"FE{datos.marca}-C%") == [f"FE{datos.marca}-C%"]
    assert await _codigos(client, datos, q=f"FE{datos.marca}-_1") == []


async def test_la_busqueda_parcial_sigue_funcionando(client, datos: _Datos) -> None:
    m = datos.marca
    assert await _codigos(client, datos, laboratorio="lab 10") == [f"FE{m}-C%", f"FE{m}-D1"]
    assert await _codigos(client, datos, ubicacion="mesa") == [f"FE{m}-C%", f"FE{m}-D1"]
    assert await _codigos(client, datos, q=f"fe{m}-b") == [f"FE{m}-B1"]
