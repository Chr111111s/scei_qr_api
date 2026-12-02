"""HU-ST-06: la solución no se edita; después de resolver se agregan notas."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import time_ns

import pytest
from sqlalchemy import delete, select, update

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import (
    Equipo,
    Incidencia,
    IncidenciaCambio,
    IncidenciaNota,
    Usuario,
)
from app.infrastructure.db.repositories import SqlAlchemyIncidentRepository
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia


@dataclass
class _Datos:
    equipo: int
    ids: dict[str, int]
    cabeceras: dict[str, dict[str, str]]


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    # Cada prueba usa su propio event loop: no se reutilizan conexiones del anterior.
    await engine.dispose()
    marca = time_ns()
    roles = {
        "alumno": Rol.ALUMNO,
        "otro_alumno": Rol.ALUMNO,
        "admin": Rol.ADMIN,
        "t1": Rol.SOPORTE,
        "t2": Rol.SOPORTE,
    }
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"no-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in roles.items()
        }
        equipo = Equipo(
            codigo=f"NO-{marca}", nombre="Equipo", ubicacion="Fila A", qr_token=f"no-{marca}"
        )
        session.add_all([*usuarios.values(), equipo])
        await session.commit()
        ids = {nombre: usuario.id for nombre, usuario in usuarios.items()}
        equipo_id = equipo.id

    cabeceras = {nombre: await _cabeceras(client, f"no-{marca}-{nombre}") for nombre in roles}
    yield _Datos(equipo_id, ids, cabeceras)

    async with SessionLocal() as session:
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
        await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
        await session.commit()
    await engine.dispose()


async def _crear(datos: _Datos, estado: EstadoIncidencia = RESUELTA, tecnico="t1") -> int:
    async with SessionLocal() as session:
        fila = Incidencia(
            equipo_id=datos.equipo,
            reportada_por_id=datos.ids["alumno"],
            atendida_por_id=datos.ids[tecnico] if tecnico else None,
            tipo=TipoIncidencia.RED,
            titulo="Red",
            descripcion="Sin red",
            estado=estado,
            solucion="Cable cambiado" if estado == RESUELTA else None,
            creada_en=utcnow() - timedelta(hours=1),
        )
        session.add(fila)
        await session.commit()
        return fila.id


async def _nota(
    client, datos: _Datos, id_: int, texto: object = "Revisado", quien="t1", clave=None
):
    cuerpo: dict[str, object] = {"texto": texto}
    if clave is not None:
        cuerpo["idempotencyKey"] = clave
    return await client.post(f"{RUTA}/{id_}/notas", headers=datos.cabeceras[quien], json=cuerpo)


async def _guardado(id_: int) -> tuple:
    async with SessionLocal() as session:
        fila = await session.get(Incidencia, id_)
        assert fila is not None
        notas = (
            await session.execute(
                select(IncidenciaNota)
                .where(IncidenciaNota.incidencia_id == id_)
                .order_by(IncidenciaNota.id)
            )
        ).scalars()
        cambios = await session.scalar(
            select(IncidenciaCambio.id).where(IncidenciaCambio.incidencia_id == id_).limit(1)
        )
        return (
            fila.estado,
            fila.solucion,
            [(n.texto, n.autor_id) for n in notas],
            cambios is None,
        )


def _fecha(valor: str) -> datetime:
    return datetime.fromisoformat(valor).replace(tzinfo=None)


async def test_agrega_una_nota_con_autor_y_fecha(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    antes = utcnow() - timedelta(milliseconds=1)

    response = await _nota(client, datos, id_, "  Se volvió a revisar ñ  ", clave="k1")

    despues = utcnow() + timedelta(milliseconds=1)
    assert response.status_code == 200, response.text
    detalle = response.json()
    assert detalle["id"] == id_
    assert detalle["estado"] == "RESUELTA"
    assert detalle["solucion"] == "Cable cambiado"
    [nota] = detalle["notas"]
    assert nota["texto"] == "Se volvió a revisar ñ"
    assert nota["autor"] == {
        "id": datos.ids["t1"],
        "username": nota["autor"]["username"],
        "fullName": "Persona t1",
    }
    assert antes <= _fecha(nota["fecha"]) <= despues
    assert isinstance(nota["id"], int)
    # Agregar una nota no es un cambio de estado.
    assert await _guardado(id_) == (
        RESUELTA,
        "Cable cambiado",
        [("Se volvió a revisar ñ", datos.ids["t1"])],
        True,
    )


async def test_cualquier_tecnico_agrega_notas_en_orden(client, datos: _Datos) -> None:
    id_ = await _crear(datos)

    for quien, texto in (("t1", "Primera"), ("t2", "Segunda"), ("t1", "Tercera")):
        assert (await _nota(client, datos, id_, texto, quien)).status_code == 200

    detalle = (await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras["t1"])).json()
    assert [(n["texto"], n["autor"]["fullName"]) for n in detalle["notas"]] == [
        ("Primera", "Persona t1"),
        ("Segunda", "Persona t2"),
        ("Tercera", "Persona t1"),
    ]
    fechas = [_fecha(n["fecha"]) for n in detalle["notas"]]
    assert fechas == sorted(fechas)
    assert (await _guardado(id_))[1] == "Cable cambiado"


@pytest.mark.parametrize(("estado", "tecnico"), [(PENDIENTE, None), (EN_ATENCION, "t1")])
async def test_solo_en_incidencias_resueltas(client, datos: _Datos, estado, tecnico) -> None:
    id_ = await _crear(datos, estado, tecnico)

    response = await _nota(client, datos, id_, clave="k1")

    assert response.status_code == 409
    assert response.json()["message"] == "Solo se pueden agregar notas a incidencias resueltas"
    assert (await _guardado(id_))[2] == []


@pytest.mark.parametrize("texto", ["", "   \n ", "a\x00b", "x" * 1001, None, 5, ["x"]])
async def test_nota_invalida_responde_400(client, datos: _Datos, texto: object) -> None:
    id_ = await _crear(datos)

    response = await _nota(client, datos, id_, texto)

    assert response.status_code == 400
    assert (await _guardado(id_))[2] == []


async def test_acepta_1000_caracteres(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    response = await _nota(client, datos, id_, " " + "ñ" * 1000 + " ")
    assert response.status_code == 200
    assert response.json()["notas"][0]["texto"] == "ñ" * 1000


@pytest.mark.parametrize("clave", ["x" * 129, "a\x00b", 5])
async def test_clave_invalida_responde_400(client, datos: _Datos, clave: object) -> None:
    id_ = await _crear(datos)
    assert (await _nota(client, datos, id_, clave=clave)).status_code == 400
    assert (await _guardado(id_))[2] == []


async def test_reintentar_con_la_misma_clave_no_duplica(client, datos: _Datos) -> None:
    id_ = await _crear(datos)

    respuestas = [await _nota(client, datos, id_, "Revisado", clave=" k1 ") for _ in range(3)]

    assert [r.status_code for r in respuestas] == [200] * 3
    assert respuestas[0].json()["notas"] == respuestas[2].json()["notas"]
    assert (await _guardado(id_))[2] == [("Revisado", datos.ids["t1"])]


async def test_otra_clave_u_otro_autor_es_otra_nota(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    otra = await _crear(datos)

    for quien, clave, incidencia in (
        ("t1", "k1", id_),
        ("t1", "k2", id_),
        ("t2", "k1", id_),
        ("t1", "k1", otra),
        # Sin clave cada envío es una nota nueva.
        ("t1", None, id_),
        ("t1", "   ", id_),
    ):
        assert (await _nota(client, datos, incidencia, "Igual", quien, clave)).status_code == 200

    t1, t2 = datos.ids["t1"], datos.ids["t2"]
    assert (await _guardado(id_))[2] == [("Igual", t1), ("Igual", t1), ("Igual", t2)] + [
        ("Igual", t1)
    ] * 2
    assert (await _guardado(otra))[2] == [("Igual", t1)]


async def test_la_misma_nota_a_la_vez_se_guarda_una_vez(client, datos: _Datos, monkeypatch) -> None:
    id_ = await _crear(datos)
    barrera = asyncio.Barrier(4)
    original = SqlAlchemyIncidentRepository.add_note

    async def esperar(self, *args, **kwargs):
        # Todas ya revisaron que la clave no existía.
        await barrera.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "add_note", esperar)

    respuestas = await asyncio.wait_for(
        asyncio.gather(*(_nota(client, datos, id_, "Revisado", clave="k1") for _ in range(4))),
        timeout=60,
    )

    assert [r.status_code for r in respuestas] == [200] * 4
    assert (await _guardado(id_))[2] == [("Revisado", datos.ids["t1"])]


async def test_la_solucion_no_se_edita_despues_de_cerrar(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    await _nota(client, datos, id_, "Nota")

    otra = await client.patch(
        f"{RUTA}/{id_}/solucion", headers=datos.cabeceras["t1"], json={"solucion": "Otra"}
    )
    reabrir = await client.patch(
        f"{RUTA}/{id_}/estado", headers=datos.cabeceras["t1"], json={"estado": "EN_ATENCION"}
    )

    assert (otra.status_code, reabrir.status_code) == (409, 409)
    assert await _guardado(id_) == (RESUELTA, "Cable cambiado", [("Nota", datos.ids["t1"])], True)


async def test_solo_soporte_con_cuenta_activa(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    for quien in ("alumno", "otro_alumno", "admin"):
        assert (await _nota(client, datos, id_, quien=quien)).status_code == 403
    sin_sesion = await client.post(f"{RUTA}/{id_}/notas", json={"texto": "x"})
    assert sin_sesion.status_code == 401
    async with SessionLocal() as session:
        await session.execute(
            update(Usuario).where(Usuario.id == datos.ids["t2"]).values(activo=False)
        )
        await session.commit()
    assert (await _nota(client, datos, id_, quien="t2")).status_code == 401
    assert (await _guardado(id_))[2] == []


@pytest.mark.parametrize(("id_", "codigo"), [(2_147_483_647, 404), (0, 400), ("abc", 400)])
async def test_incidencia_inexistente_o_invalida(client, datos: _Datos, id_, codigo) -> None:
    response = await client.post(
        f"{RUTA}/{id_}/notas", headers=datos.cabeceras["t1"], json={"texto": "x"}
    )
    assert response.status_code == codigo


async def test_todos_los_que_la_consultan_ven_las_notas(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    sin_notas = await _crear(datos)
    await _nota(client, datos, id_, "Se cambió también el switch", "t2")

    for quien in ("alumno", "t1", "t2", "admin"):
        detalle = (await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras[quien])).json()
        assert detalle["solucion"] == "Cable cambiado"
        assert [n["texto"] for n in detalle["notas"]] == ["Se cambió también el switch"]
        vacio = (await client.get(f"{RUTA}/{sin_notas}", headers=datos.cabeceras[quien])).json()
        assert vacio["notas"] == []
    ajeno = await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras["otro_alumno"])
    assert ajeno.status_code == 403
    assert "notas" not in ajeno.text


async def test_borrar_al_autor_conserva_la_nota(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    await _nota(client, datos, id_, "Hecho", "t2")
    async with SessionLocal() as session:
        await session.execute(delete(Usuario).where(Usuario.id == datos.ids["t2"]))
        await session.commit()

    detalle = (await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras["alumno"])).json()

    assert [(n["texto"], n["autor"]) for n in detalle["notas"]] == [("Hecho", None)]
