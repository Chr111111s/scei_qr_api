"""HU-AL-05: historial paginado del alumno, filtrado por el usuario del token."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import EstadoUso, Rol
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/usos/mis-registros"
CLAVE = "Password123!"


@dataclass
class _Datos:
    con_usos_id: int
    equipo_id: int
    con_usos: str
    otro: str
    sin_usos: str
    esperados: list[int]
    ajenos: list[int]


@pytest.fixture
async def datos() -> AsyncIterator[_Datos]:
    # Cada prueba usa su propio event loop: no se reutilizan conexiones del anterior.
    await engine.dispose()
    marca = time_ns()
    ahora = utcnow()
    async with SessionLocal() as session:
        alumnos = [
            Usuario(
                username=f"hist-{marca}-{i}",
                password_hash=hash_password(CLAVE),
                full_name="Alumno historial",
                rol=Rol.ALUMNO,
                activo=True,
            )
            for i in range(3)
        ]
        equipo = Equipo(
            codigo=f"HIST-{marca}",
            nombre="Equipo historial",
            ubicacion="Fila A",
            laboratorio="Laboratorio 1",
            qr_token=f"hist-{marca}",
        )
        session.add_all([*alumnos, equipo])
        await session.flush()

        def finalizado(alumno: Usuario, horas: int) -> Uso:
            inicio = ahora - timedelta(hours=horas)
            return Uso(
                alumno_id=alumno.id,
                equipo_id=equipo.id,
                inicio=inicio,
                fin=inicio + timedelta(minutes=30),
                estado=EstadoUso.FINALIZADO,
            )

        # Cronología desordenada y varios inicios idénticos: el orden no depende del id.
        propios = [finalizado(alumnos[0], horas) for horas in (4, 2, 2, 2, 6, 5)]
        propios.append(
            Uso(
                alumno_id=alumnos[0].id,
                equipo_id=equipo.id,
                inicio=ahora,
                estado=EstadoUso.ACTIVO,
            )
        )
        ajenos = [finalizado(alumnos[1], horas) for horas in (1, 3)]
        session.add_all([*propios, *ajenos])
        await session.commit()
        ordenados = sorted(propios, key=lambda uso: (uso.inicio, uso.id), reverse=True)
        usuarios = [alumno.id for alumno in alumnos]
        equipo_id = equipo.id
        resultado = _Datos(
            con_usos_id=usuarios[0],
            equipo_id=equipo_id,
            con_usos=alumnos[0].username,
            otro=alumnos[1].username,
            sin_usos=alumnos[2].username,
            esperados=[uso.id for uso in ordenados],
            ajenos=[uso.id for uso in ajenos],
        )

    yield resultado

    async with SessionLocal() as session:
        await session.execute(delete(Uso).where(Uso.equipo_id == equipo_id))
        await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
        await session.execute(delete(Usuario).where(Usuario.id.in_(usuarios)))
        await session.commit()
    await engine.dispose()


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


async def _ids(client, cabeceras: dict[str, str], **params: int) -> list[int]:
    response = await client.get(RUTA, headers=cabeceras, params=params)
    assert response.status_code == 200, response.text
    return [item["id"] for item in response.json()]


async def test_sin_parametros_devuelve_la_lista_completa(client, datos: _Datos) -> None:
    """HU-AL-04 depende de esta respuesta para encontrar el uso activo."""
    cabeceras = await _cabeceras(client, datos.con_usos)

    response = await client.get(RUTA, headers=cabeceras)

    assert response.status_code == 200
    registros = response.json()
    assert isinstance(registros, list)
    assert [item["id"] for item in registros] == datos.esperados
    assert registros[0]["estado"] == "ACTIVO"
    assert registros[0]["fin"] is None
    assert registros[1]["fin"] is not None
    assert registros[0]["equipo"]["laboratorio"] == "Laboratorio 1"


async def test_las_paginas_recorren_todo_sin_repetir_ni_omitir(client, datos: _Datos) -> None:
    cabeceras = await _cabeceras(client, datos.con_usos)

    # Páginas de 2: un corte cae entre registros con el mismo inicio.
    recibidos = pagina = await _ids(client, cabeceras, limit=2)
    tamanos = [len(pagina)]
    while pagina:
        pagina = await _ids(client, cabeceras, limit=2, antesDeId=recibidos[-1])
        recibidos = recibidos + pagina
        tamanos.append(len(pagina))

    assert tamanos == [2, 2, 2, 1, 0]
    assert recibidos == datos.esperados


async def test_usos_nuevos_entre_paginas_no_mueven_el_limite(client, datos: _Datos) -> None:
    cabeceras = await _cabeceras(client, datos.con_usos)
    primera = await _ids(client, cabeceras, limit=3)

    # Entran más usos nuevos que una página completa.
    async with SessionLocal() as session:
        futuro = utcnow() + timedelta(hours=1)
        session.add_all(
            [
                Uso(
                    alumno_id=datos.con_usos_id,
                    equipo_id=datos.equipo_id,
                    inicio=futuro + timedelta(minutes=i),
                    fin=futuro + timedelta(minutes=i, seconds=30),
                    estado=EstadoUso.FINALIZADO,
                )
                for i in range(4)
            ]
        )
        await session.commit()

    segunda = await _ids(client, cabeceras, limit=3, antesDeId=primera[-1])
    tercera = await _ids(client, cabeceras, limit=3, antesDeId=segunda[-1])

    assert primera + segunda + tercera == datos.esperados


@pytest.mark.parametrize("ajeno", [True, False])
async def test_antes_de_un_registro_ajeno_o_inexistente_responde_400(
    client, datos: _Datos, ajeno: bool
) -> None:
    cabeceras = await _cabeceras(client, datos.con_usos)
    antes_de_id = datos.ajenos[0] if ajeno else 2_147_483_647

    response = await client.get(
        RUTA, headers=cabeceras, params={"limit": 3, "antesDeId": antes_de_id}
    )

    assert response.status_code == 400
    assert response.json()["message"] == "antesDeId inválido"


async def test_solo_devuelve_los_registros_del_alumno_autenticado(client, datos: _Datos) -> None:
    cabeceras = await _cabeceras(client, datos.otro)

    assert await _ids(client, cabeceras, limit=100) == datos.ajenos
    # Intentar elegir a otro alumno por parámetro no tiene efecto.
    assert await _ids(client, cabeceras, limit=100, alumnoId=1) == datos.ajenos


async def test_sin_registros_devuelve_lista_vacia(client, datos: _Datos) -> None:
    cabeceras = await _cabeceras(client, datos.sin_usos)

    assert await _ids(client, cabeceras, limit=20) == []


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"limit": "abc"},
        {"limit": 20, "antesDeId": 0},
        {"limit": 20, "antesDeId": 2_147_483_648},
        {"limit": 20, "antesDeId": "abc"},
    ],
)
async def test_parametros_invalidos_responden_400(client, datos: _Datos, params: dict) -> None:
    cabeceras = await _cabeceras(client, datos.con_usos)

    response = await client.get(RUTA, headers=cabeceras, params=params)

    assert response.status_code == 400


async def test_requiere_sesion_de_alumno(client) -> None:
    await engine.dispose()
    assert (await client.get(RUTA, params={"limit": 20})).status_code == 401
    cabeceras = await _cabeceras(client, "admin")
    response = await client.get(RUTA, headers=cabeceras, params={"limit": 20})
    assert response.status_code == 403
    await engine.dispose()
