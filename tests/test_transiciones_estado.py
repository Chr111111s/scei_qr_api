"""HU-ST-05 y HU-ST-06: transiciones de estado, solución y permisos del técnico asignado."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from time import time_ns

import pytest
from sqlalchemy import delete, select, update

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Usuario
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
    roles = {"alumno": Rol.ALUMNO, "admin": Rol.ADMIN, "t1": Rol.SOPORTE, "t2": Rol.SOPORTE}
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"te-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in roles.items()
        }
        equipo = Equipo(
            codigo=f"TE-{marca}", nombre="Equipo", ubicacion="Fila A", qr_token=f"te-{marca}"
        )
        session.add_all([*usuarios.values(), equipo])
        await session.commit()
        ids = {nombre: usuario.id for nombre, usuario in usuarios.items()}
        equipo_id = equipo.id

    cabeceras = {nombre: await _cabeceras(client, f"te-{marca}-{nombre}") for nombre in roles}
    yield _Datos(equipo_id, ids, cabeceras)

    async with SessionLocal() as session:
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
        await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
        await session.commit()
    await engine.dispose()


async def _crear(datos: _Datos, estado: EstadoIncidencia = EN_ATENCION, tecnico="t1") -> int:
    async with SessionLocal() as session:
        fila = Incidencia(
            equipo_id=datos.equipo,
            reportada_por_id=datos.ids["alumno"],
            atendida_por_id=datos.ids[tecnico] if tecnico else None,
            tipo=TipoIncidencia.RED,
            titulo="Red",
            descripcion="Sin red",
            estado=estado,
            creada_en=utcnow() - timedelta(hours=1),
        )
        session.add(fila)
        await session.commit()
        return fila.id


async def _resolver(client, datos: _Datos, id_: int, quien="t1", solucion: object = "Cable"):
    return await client.patch(
        f"{RUTA}/{id_}/solucion", headers=datos.cabeceras[quien], json={"solucion": solucion}
    )


async def _estado(client, datos: _Datos, id_: int, estado: str, quien="t1"):
    return await client.patch(
        f"{RUTA}/{id_}/estado", headers=datos.cabeceras[quien], json={"estado": estado}
    )


async def _guardado(id_: int) -> tuple:
    async with SessionLocal() as session:
        fila = await session.get(Incidencia, id_)
        assert fila is not None
        stmt = (
            select(IncidenciaCambio)
            .where(IncidenciaCambio.incidencia_id == id_)
            .order_by(IncidenciaCambio.id)
        )
        cambios = (await session.execute(stmt)).scalars().all()
        return (
            fila.estado,
            fila.atendida_por_id,
            fila.solucion,
            [(c.estado_anterior, c.estado_nuevo, c.usuario_id) for c in cambios],
        )


async def test_el_asignado_la_resuelve_con_solucion_y_fecha(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    antes = utcnow() - timedelta(milliseconds=1)

    response = await _resolver(client, datos, id_, solucion="  Cable de red cambiado ñ  ")

    assert response.status_code == 200, response.text
    assert response.json()["estado"] == "RESUELTA"
    assert response.json()["solucion"] == "Cable de red cambiado ñ"
    t1 = datos.ids["t1"]
    assert await _guardado(id_) == (
        RESUELTA,
        t1,
        "Cable de red cambiado ñ",
        [(EN_ATENCION, RESUELTA, t1)],
    )
    async with SessionLocal() as session:
        fecha = await session.scalar(
            select(IncidenciaCambio.creado_en).where(IncidenciaCambio.incidencia_id == id_)
        )
    assert fecha is not None and antes <= fecha <= utcnow()


async def test_otro_tecnico_no_puede_resolverla(client, datos: _Datos) -> None:
    id_ = await _crear(datos)

    response = await _resolver(client, datos, id_, quien="t2")

    assert response.status_code == 403
    assert response.json()["message"] == "Solo el técnico asignado puede resolver la incidencia"
    assert await _guardado(id_) == (EN_ATENCION, datos.ids["t1"], None, [])


@pytest.mark.parametrize(
    ("estado", "tecnico", "codigo", "mensaje"),
    [
        (PENDIENTE, None, 409, "Toma la incidencia antes de resolverla"),
        (EN_ATENCION, None, 409, "Nadie atiende la incidencia. Tómala antes de resolverla"),
        (RESUELTA, "t2", 409, "La incidencia ya fue resuelta"),
        (RESUELTA, "t1", 409, "La incidencia ya fue resuelta"),
    ],
)
async def test_no_se_puede_resolver_en_ese_estado(
    client, datos: _Datos, estado, tecnico, codigo: int, mensaje: str
) -> None:
    id_ = await _crear(datos, estado, tecnico)
    antes = await _guardado(id_)

    response = await _resolver(client, datos, id_)

    assert response.status_code == codigo
    assert response.json()["message"] == mensaje
    assert await _guardado(id_) == antes


async def test_estado_no_resuelve_sin_solucion(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    for quien in ("t1", "t2"):
        response = await _estado(client, datos, id_, "RESUELTA", quien)
        assert response.status_code == 400
        assert "solución" in response.json()["message"]
    assert await _guardado(id_) == (EN_ATENCION, datos.ids["t1"], None, [])


@pytest.mark.parametrize(
    ("estado", "tecnico", "nuevo"),
    [
        (EN_ATENCION, "t1", "PENDIENTE"),
        (EN_ATENCION, "t1", "EN_ATENCION"),
        (RESUELTA, "t1", "PENDIENTE"),
        (RESUELTA, "t1", "EN_ATENCION"),
        (PENDIENTE, None, "PENDIENTE"),
    ],
)
async def test_transiciones_no_permitidas(client, datos: _Datos, estado, tecnico, nuevo) -> None:
    id_ = await _crear(datos, estado, tecnico)
    antes = await _guardado(id_)

    response = await _estado(client, datos, id_, nuevo)

    assert response.status_code == 409
    assert "Transición no permitida" in response.json()["message"]
    assert await _guardado(id_) == antes


@pytest.mark.parametrize(
    "solucion",
    ["", "   \n ", "a\x00b", "x" * 2001, None, 5, ["x"]],
)
async def test_solucion_invalida_responde_400(client, datos: _Datos, solucion: object) -> None:
    id_ = await _crear(datos)

    response = await _resolver(client, datos, id_, solucion=solucion)

    assert response.status_code == 400
    assert await _guardado(id_) == (EN_ATENCION, datos.ids["t1"], None, [])


async def test_acepta_2000_caracteres(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    response = await _resolver(client, datos, id_, solucion="ñ" * 2000)
    assert response.status_code == 200
    assert response.json()["solucion"] == "ñ" * 2000


async def test_repetir_la_misma_solucion_es_correcto(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    respuestas = [await _resolver(client, datos, id_, solucion=s) for s in ("Listo", " Listo ")]

    assert [r.status_code for r in respuestas] == [200, 200]
    assert len((await _guardado(id_))[3]) == 1
    # Otra solución ya no es un reintento.
    distinta = await _resolver(client, datos, id_, solucion="Otra cosa")
    assert distinta.status_code == 409
    assert (await _guardado(id_))[2] == "Listo"


def _en_barrera(monkeypatch, partes: int) -> None:
    barrera = asyncio.Barrier(partes)
    original = SqlAlchemyIncidentRepository._cambiar
    listas: set[int] = set()

    async def esperar(self, *args, **kwargs):
        if id(self) not in listas:
            listas.add(id(self))
            await barrera.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", esperar)


async def test_la_misma_solucion_a_la_vez_registra_un_cambio(
    client, datos: _Datos, monkeypatch
) -> None:
    id_ = await _crear(datos)
    _en_barrera(monkeypatch, 4)

    respuestas = await asyncio.wait_for(
        asyncio.gather(*(_resolver(client, datos, id_, solucion="Listo") for _ in range(4))),
        timeout=60,
    )

    assert [r.status_code for r in respuestas] == [200] * 4
    assert len((await _guardado(id_))[3]) == 1


async def test_quien_deja_de_ser_el_asignado_no_la_resuelve(
    client, datos: _Datos, monkeypatch
) -> None:
    """Pasa las validaciones, pero se reasigna antes de guardar."""
    id_ = await _crear(datos)
    original = SqlAlchemyIncidentRepository._cambiar

    async def reasignar_antes(self, *args, **kwargs):
        async with SessionLocal() as otra:
            await otra.execute(
                update(Incidencia)
                .where(Incidencia.id == id_)
                .values(atendida_por_id=datos.ids["t2"])
            )
            await otra.commit()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", reasignar_antes)
    response = await _resolver(client, datos, id_)

    assert response.status_code == 403
    assert await _guardado(id_) == (EN_ATENCION, datos.ids["t2"], None, [])


async def test_solo_soporte_con_cuenta_activa(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    for quien in ("alumno", "admin"):
        assert (await _resolver(client, datos, id_, quien=quien)).status_code == 403
        assert (await _estado(client, datos, id_, "RESUELTA", quien)).status_code == 403
    sin_sesion = await client.patch(f"{RUTA}/{id_}/solucion", json={"solucion": "x"})
    assert sin_sesion.status_code == 401
    async with SessionLocal() as session:
        await session.execute(
            update(Usuario).where(Usuario.id == datos.ids["t1"]).values(activo=False)
        )
        await session.commit()
    assert (await _resolver(client, datos, id_)).status_code == 401
    assert await _guardado(id_) == (EN_ATENCION, datos.ids["t1"], None, [])


async def test_si_falla_el_historial_no_queda_resuelta(
    client, datos: _Datos, monkeypatch
) -> None:
    id_ = await _crear(datos)
    original = SqlAlchemyIncidentRepository._cambiar

    async def autor_inexistente(self, *args, **kwargs):
        return await original(self, *args, **{**kwargs, "autor_id": 2_147_483_647})

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", autor_inexistente)
    assert (await _resolver(client, datos, id_)).status_code == 409
    assert await _guardado(id_) == (EN_ATENCION, datos.ids["t1"], None, [])


async def test_alumno_y_soporte_ven_el_resultado(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    await _resolver(client, datos, id_, solucion="Cable cambiado")

    for quien in ("alumno", "t2", "admin"):
        detalle = (await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras[quien])).json()
        assert detalle["estado"] == "RESUELTA"
        assert detalle["solucion"] == "Cable cambiado"
        assert detalle["historial"][-1]["estadoNuevo"] == "RESUELTA"
        assert detalle["historial"][-1]["usuario"]["fullName"] == "Persona t1"
    mios = await client.get(f"{RUTA}/mis-reportes", headers=datos.cabeceras["alumno"])
    assert [(r["estado"], r["solucion"]) for r in mios.json()] == [("RESUELTA", "Cable cambiado")]
