"""HU-ST-04: tomar incidencias, asignación y control de concurrencia."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import timedelta
from time import time_ns

import pytest
from sqlalchemy import delete, select

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Usuario
from app.infrastructure.db.repositories import SqlAlchemyIncidentRepository
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"
TECNICOS = 10
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia


@dataclass
class _Datos:
    equipo: int
    laboratorio: str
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
    roles = {"alumno": Rol.ALUMNO, "admin": Rol.ADMIN}
    roles |= {f"t{i}": Rol.SOPORTE for i in range(TECNICOS)}
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"to-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in roles.items()
        }
        equipo = Equipo(
            codigo=f"TO-{marca}",
            nombre="Equipo",
            ubicacion="Fila A",
            laboratorio=f"Lab {marca}",
            qr_token=f"to-{marca}",
        )
        session.add_all([*usuarios.values(), equipo])
        await session.commit()
        ids = {nombre: usuario.id for nombre, usuario in usuarios.items()}
        equipo_id = equipo.id

    cabeceras = {nombre: await _cabeceras(client, f"to-{marca}-{nombre}") for nombre in roles}
    yield _Datos(equipo_id, f"Lab {marca}", ids, cabeceras)

    async with SessionLocal() as session:
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
        await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
        await session.commit()
    await engine.dispose()


async def _crear(
    datos: _Datos,
    estado: EstadoIncidencia = PENDIENTE,
    tecnico: str | None = None,
    horas: int = 0,
) -> int:
    async with SessionLocal() as session:
        fila = Incidencia(
            equipo_id=datos.equipo,
            reportada_por_id=datos.ids["alumno"],
            atendida_por_id=datos.ids[tecnico] if tecnico else None,
            tipo=TipoIncidencia.RED,
            titulo="Red",
            descripcion="Sin red",
            estado=estado,
            creada_en=utcnow() - timedelta(hours=horas),
        )
        session.add(fila)
        await session.commit()
        return fila.id


async def _tomar(client, datos: _Datos, id_: int, quien: str = "t0"):
    return await client.patch(f"{RUTA}/{id_}/tomar", headers=datos.cabeceras[quien])


async def _guardado(id_: int) -> tuple[EstadoIncidencia, int | None, list[tuple]]:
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
            [(c.estado_anterior, c.estado_nuevo, c.usuario_id) for c in cambios],
        )


async def test_tomar_asigna_tecnico_estado_y_fecha(client, datos: _Datos) -> None:
    id_ = await _crear(datos, horas=1)
    antes = utcnow() - timedelta(milliseconds=1)

    response = await _tomar(client, datos, id_)

    assert response.status_code == 200, response.text
    assert response.json()["estado"] == "EN_ATENCION"
    assert response.json()["atendidaPor"]["fullName"] == "Persona t0"
    t0 = datos.ids["t0"]
    assert await _guardado(id_) == (EN_ATENCION, t0, [(PENDIENTE, EN_ATENCION, t0)])
    async with SessionLocal() as session:
        stmt = select(IncidenciaCambio.creado_en).where(IncidenciaCambio.incidencia_id == id_)
        assert antes <= (await session.scalar(stmt) or antes - timedelta(1)) <= utcnow()
        fila = await session.get(Incidencia, id_)
        assert fila is not None and antes <= fila.actualizada_en <= utcnow()


def _en_barrera(monkeypatch, partes: int) -> None:
    """Todas las peticiones pasan las validaciones antes de que cualquiera guarde."""
    barrera = asyncio.Barrier(partes)
    original = SqlAlchemyIncidentRepository._cambiar
    listas: set[int] = set()

    async def esperar(self, *args, **kwargs):
        if id(self) not in listas:
            listas.add(id(self))
            await barrera.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", esperar)


@pytest.mark.parametrize("sin_tecnico", [False, True])
async def test_diez_tecnicos_a_la_vez_solo_uno_la_toma(
    client, datos: _Datos, monkeypatch, sin_tecnico: bool
) -> None:
    id_ = await _crear(datos, EN_ATENCION if sin_tecnico else PENDIENTE)
    _en_barrera(monkeypatch, TECNICOS)

    respuestas = await asyncio.wait_for(
        asyncio.gather(*(_tomar(client, datos, id_, f"t{i}") for i in range(TECNICOS))),
        timeout=120,
    )

    codigos = [r.status_code for r in respuestas]
    assert sorted(codigos) == [200] + [409] * (TECNICOS - 1)
    ganador = codigos.index(200)
    mensajes = {r.json()["message"] for r in respuestas if r.status_code == 409}
    assert mensajes == {f"La incidencia ya la tomó Persona t{ganador}"}
    id_ganador = datos.ids[f"t{ganador}"]
    anterior = EN_ATENCION if sin_tecnico else PENDIENTE
    assert await _guardado(id_) == (
        EN_ATENCION,
        id_ganador,
        [(anterior, EN_ATENCION, id_ganador)],
    )


async def test_el_mismo_tecnico_puede_repetirla(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    respuestas = [await _tomar(client, datos, id_) for _ in range(3)]

    assert [r.status_code for r in respuestas] == [200] * 3
    assert len((await _guardado(id_))[2]) == 1


async def test_el_mismo_tecnico_a_la_vez_registra_un_cambio(
    client, datos: _Datos, monkeypatch
) -> None:
    id_ = await _crear(datos)
    _en_barrera(monkeypatch, 4)

    respuestas = await asyncio.wait_for(
        asyncio.gather(*(_tomar(client, datos, id_) for _ in range(4))), timeout=120
    )

    assert [r.status_code for r in respuestas] == [200] * 4
    assert {r.json()["atendidaPorId"] for r in respuestas} == {datos.ids["t0"]}
    assert len((await _guardado(id_))[2]) == 1


@pytest.mark.parametrize(
    ("estado", "tecnico", "mensaje"),
    [
        (EN_ATENCION, "t1", "La incidencia ya la tomó Persona t1"),
        (RESUELTA, "t1", "La incidencia ya fue resuelta"),
        (RESUELTA, "t0", "La incidencia ya fue resuelta"),
        (RESUELTA, None, "La incidencia ya fue resuelta"),
    ],
)
async def test_no_disponible_informa_y_no_cambia_nada(
    client, datos: _Datos, estado: EstadoIncidencia, tecnico: str | None, mensaje: str
) -> None:
    id_ = await _crear(datos, estado, tecnico)

    response = await _tomar(client, datos, id_)

    assert response.status_code == 409
    assert response.json()["message"] == mensaje
    assert await _guardado(id_) == (estado, datos.ids[tecnico] if tecnico else None, [])


async def test_inexistente_responde_404(client, datos: _Datos) -> None:
    assert (await _tomar(client, datos, 2_147_483_647)).status_code == 404


async def test_una_en_atencion_sin_tecnico_se_puede_tomar(client, datos: _Datos) -> None:
    id_ = await _crear(datos, EN_ATENCION)

    assert (await _tomar(client, datos, id_)).status_code == 200

    t0 = datos.ids["t0"]
    assert await _guardado(id_) == (EN_ATENCION, t0, [(EN_ATENCION, EN_ATENCION, t0)])


async def test_cambiar_estado_a_en_atencion_tambien_asigna(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    response = await client.patch(
        f"{RUTA}/{id_}/estado", headers=datos.cabeceras["t1"], json={"estado": "EN_ATENCION"}
    )

    assert response.status_code == 200
    assert response.json()["atendidaPorId"] == datos.ids["t1"]
    # Resolverla por estado no cambia al responsable, aunque lo haga otro.
    await client.patch(
        f"{RUTA}/{id_}/estado", headers=datos.cabeceras["t2"], json={"estado": "RESUELTA"}
    )
    assert (await _guardado(id_))[:2] == (RESUELTA, datos.ids["t1"])


async def test_tomar_y_cambiar_estado_a_la_vez_dejan_un_responsable(
    client, datos: _Datos, monkeypatch
) -> None:
    id_ = await _crear(datos)
    _en_barrera(monkeypatch, 2)

    tomar, estado = await asyncio.wait_for(
        asyncio.gather(
            _tomar(client, datos, id_, "t0"),
            client.patch(
                f"{RUTA}/{id_}/estado",
                headers=datos.cabeceras["t1"],
                json={"estado": "EN_ATENCION"},
            ),
        ),
        timeout=60,
    )

    assert sorted([tomar.status_code, estado.status_code]) == [200, 409]
    ganador = datos.ids["t0" if tomar.status_code == 200 else "t1"]
    assert await _guardado(id_) == (EN_ATENCION, ganador, [(PENDIENTE, EN_ATENCION, ganador)])


async def _lista(client, datos: _Datos, quien: str = "t0", **params) -> list[int]:
    response = await client.get(
        RUTA,
        headers=datos.cabeceras[quien],
        params={"laboratorio": datos.laboratorio, **params},
    )
    assert response.status_code == 200, response.text
    return [r["id"] for r in response.json()]


async def test_mis_incidencias_solo_las_mias_y_con_filtros(client, datos: _Datos) -> None:
    mia_vieja = await _crear(datos, EN_ATENCION, "t0", horas=5)
    mia = await _crear(datos, EN_ATENCION, "t0", horas=1)
    mia_resuelta = await _crear(datos, RESUELTA, "t0", horas=9)
    ajena = await _crear(datos, EN_ATENCION, "t1", horas=2)
    libre = await _crear(datos, horas=3)

    assert await _lista(client, datos) == [libre, mia_vieja, ajena, mia, mia_resuelta]
    assert await _lista(client, datos, asignadas="mias") == [mia_vieja, mia, mia_resuelta]
    assert await _lista(client, datos, quien="t1", asignadas="mias") == [ajena]
    assert await _lista(client, datos, quien="t2", asignadas="mias") == []
    assert await _lista(client, datos, quien="admin", asignadas="mias") == []
    assert await _lista(client, datos, asignadas="mias", estado="RESUELTA") == [mia_resuelta]
    hace_dos = (utcnow() - timedelta(hours=2)).isoformat()
    assert await _lista(client, datos, asignadas="mias", desde=hace_dos) == [mia]
    assert await _lista(client, datos, asignadas="mias", laboratorio="otro") == []

    # Al tomarla aparece en la sección.
    await _tomar(client, datos, libre)
    assert await _lista(client, datos, asignadas="mias") == [mia_vieja, libre, mia, mia_resuelta]


async def test_no_se_puede_elegir_a_otro_tecnico(client, datos: _Datos) -> None:
    ajena = await _crear(datos, EN_ATENCION, "t1")
    libre = await _crear(datos)
    otro = str(datos.ids["t1"])

    for params in ({"tecnicoId": otro}, {"tecnico_id": otro}, {"atendidaPorId": otro}):
        assert ajena not in await _lista(client, datos, asignadas="mias", **params)
    response = await client.get(
        RUTA, headers=datos.cabeceras["t0"], params={"asignadas": otro}
    )
    assert response.status_code == 400

    tomada = await client.patch(
        f"{RUTA}/{libre}/tomar",
        headers=datos.cabeceras["t0"],
        params={"tecnicoId": otro},
        json={"tecnicoId": otro, "atendidaPorId": otro},
    )
    assert tomada.status_code == 200
    assert (await _guardado(libre))[1] == datos.ids["t0"]


async def test_solo_soporte_con_cuenta_activa_puede_tomar(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    for quien in ("alumno", "admin"):
        assert (await _tomar(client, datos, id_, quien)).status_code == 403
    assert (await client.patch(f"{RUTA}/{id_}/tomar")).status_code == 401
    async with SessionLocal() as session:
        tecnico = await session.get(Usuario, datos.ids["t0"])
        assert tecnico is not None
        tecnico.activo = False
        await session.commit()
    assert (await _tomar(client, datos, id_)).status_code == 401
    assert await _guardado(id_) == (PENDIENTE, None, [])


async def test_si_falla_el_historial_no_queda_asignada(client, datos: _Datos, monkeypatch) -> None:
    id_ = await _crear(datos)
    original = SqlAlchemyIncidentRepository._cambiar

    async def autor_inexistente(self, *args, **kwargs):
        # La llave foránea hace fallar el guardado del historial.
        return await original(self, *args, **{**kwargs, "autor_id": 2_147_483_647})

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", autor_inexistente)
    assert (await _tomar(client, datos, id_)).status_code == 409
    assert await _guardado(id_) == (PENDIENTE, None, [])


async def test_el_alumno_ve_quien_la_atiende(client, datos: _Datos) -> None:
    id_ = await _crear(datos)
    await _tomar(client, datos, id_)

    response = await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras["alumno"])

    assert response.json()["estado"] == "EN_ATENCION"
    assert response.json()["atendidaPor"]["fullName"] == "Persona t0"
