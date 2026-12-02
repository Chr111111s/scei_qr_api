"""HU-AL-07: consulta de los reportes del alumno, detalle e historial de estados."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import time_ns

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, Rol
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Usuario
from app.infrastructure.db.repositories import SqlAlchemyIncidentRepository
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"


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
        "otro": Rol.ALUMNO,
        "tecnico1": Rol.SOPORTE,
        "tecnico2": Rol.SOPORTE,
        "admin": Rol.ADMIN,
    }
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"hi-{marca}-{nombre}",
                password_hash=hash_password(CLAVE),
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in roles.items()
        }
        equipo = Equipo(
            codigo=f"HI-{marca}", nombre="Equipo", ubicacion="Fila A", qr_token=f"hi-{marca}"
        )
        session.add_all([*usuarios.values(), equipo])
        await session.commit()
        ids = {nombre: usuario.id for nombre, usuario in usuarios.items()}
        logins = {nombre: usuario.username for nombre, usuario in usuarios.items()}
        equipo_id = equipo.id

    yield _Datos(
        equipo_id, ids, {nombre: await _cabeceras(client, u) for nombre, u in logins.items()}
    )

    async with SessionLocal() as session:
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
        await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
        await session.commit()
    await engine.dispose()


async def _reportar(client, datos: _Datos, quien: str = "alumno", **campos: str) -> dict:
    response = await client.post(
        RUTA,
        headers=datos.cabeceras[quien],
        data={"equipoId": str(datos.equipo), "tipo": "RED", "descripcion": "Sin red", **campos},
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _accion(client, datos: _Datos, reporte: dict, accion: str, quien="tecnico1", **body):
    return await client.patch(
        f"{RUTA}/{reporte['id']}/{accion}", headers=datos.cabeceras[quien], json=body or None
    )


async def _detalle(client, datos: _Datos, reporte: dict, quien: str = "alumno") -> dict:
    response = await client.get(f"{RUTA}/{reporte['id']}", headers=datos.cabeceras[quien])
    assert response.status_code == 200, response.text
    return response.json()


def _pasos(detalle: dict) -> list[tuple]:
    return [
        (c["estadoAnterior"], c["estadoNuevo"], c["usuario"]["id"]) for c in detalle["historial"]
    ]


async def _cambios(incident_id: int) -> int:
    async with SessionLocal() as session:
        stmt = select(IncidenciaCambio.id).where(IncidenciaCambio.incidencia_id == incident_id)
        return len((await session.execute(stmt)).all())


async def test_historial_completo_en_orden_y_con_autor(client, datos: _Datos) -> None:
    antes = utcnow() - timedelta(milliseconds=1)
    reporte = await _reportar(client, datos)
    creado = await _detalle(client, datos, reporte)
    assert creado["folio"] == reporte["folio"]
    assert _pasos(creado) == [(None, "PENDIENTE", datos.ids["alumno"])]

    assert (await _accion(client, datos, reporte, "tomar")).status_code == 200
    tomado = await _detalle(client, datos, reporte)
    assert tomado["estado"] == "EN_ATENCION"
    assert tomado["solucion"] is None

    resuelta = await _accion(client, datos, reporte, "solucion", solucion="Cable cambiado")
    assert resuelta.status_code == 200, resuelta.text
    final = await _detalle(client, datos, reporte)
    assert final["estado"] == "RESUELTA"
    assert final["solucion"] == "Cable cambiado"
    assert final["descripcion"] == "Sin red"
    assert final["atendidaPor"]["id"] == datos.ids["tecnico1"]
    assert _pasos(final) == [
        (None, "PENDIENTE", datos.ids["alumno"]),
        ("PENDIENTE", "EN_ATENCION", datos.ids["tecnico1"]),
        ("EN_ATENCION", "RESUELTA", datos.ids["tecnico1"]),
    ]
    fechas = [
        datetime.fromisoformat(c["fecha"]).replace(tzinfo=None) for c in final["historial"]
    ]
    assert fechas == sorted(fechas)
    assert antes <= fechas[0] and fechas[-1] <= utcnow()
    assert final["historial"][0]["fecha"] == final["creadaEn"]


async def test_cambiar_estado_tambien_queda_en_el_historial(client, datos: _Datos) -> None:
    reporte = await _reportar(client, datos)
    response = await _accion(client, datos, reporte, "estado", estado="EN_ATENCION")
    assert response.status_code == 200, response.text
    assert response.json()["estado"] == "EN_ATENCION"
    # HU-ST-06: resolverla exige la solución.
    sin_solucion = await _accion(client, datos, reporte, "estado", estado="RESUELTA")
    assert sin_solucion.status_code == 400
    response = await _accion(client, datos, reporte, "solucion", solucion="Listo")
    assert response.json()["estado"] == "RESUELTA"

    assert _pasos(await _detalle(client, datos, reporte))[1:] == [
        ("PENDIENTE", "EN_ATENCION", datos.ids["tecnico1"]),
        ("EN_ATENCION", "RESUELTA", datos.ids["tecnico1"]),
    ]


async def test_un_cambio_rechazado_no_se_registra(client, datos: _Datos) -> None:
    reporte = await _reportar(client, datos)

    rechazos = [
        await _accion(client, datos, reporte, "estado", estado="RESUELTA"),
        await _accion(client, datos, reporte, "estado", estado="PENDIENTE"),
        await _accion(client, datos, reporte, "solucion", solucion="x"),
        await _accion(client, datos, reporte, "tomar", quien="alumno"),
    ]
    assert [r.status_code for r in rechazos] == [409, 409, 409, 403]
    await _accion(client, datos, reporte, "tomar")
    repetida = await _accion(client, datos, reporte, "tomar", quien="tecnico2")
    assert repetida.status_code == 409

    assert await _cambios(reporte["id"]) == 2


@pytest.mark.parametrize("accion", ["tomar", "estado", "solucion"])
async def test_dos_tecnicos_a_la_vez_solo_registran_un_cambio(
    client, datos: _Datos, accion: str, monkeypatch
) -> None:
    reporte = await _reportar(client, datos)
    # Dos técnicos compiten por tomarla; solo el asignado puede resolverla (HU-ST-05), así que
    # en la solución compiten dos envíos suyos con soluciones distintas.
    envios = {
        "tomar": [("tecnico1", {}), ("tecnico2", {})],
        "estado": [(t, {"estado": "EN_ATENCION"}) for t in ("tecnico1", "tecnico2")],
        "solucion": [("tecnico1", {"solucion": "x"}), ("tecnico1", {"solucion": "y"})],
    }
    previos = 1
    if accion == "solucion":
        await _accion(client, datos, reporte, "tomar")
        previos = 2

    # Los dos pasan las validaciones antes de que cualquiera guarde.
    barrera = asyncio.Barrier(2)
    original = SqlAlchemyIncidentRepository._cambiar
    listas: set[int] = set()

    async def en_barrera(self, *args, **kwargs):
        # Solo la primera vez: quien llega tarde hace un segundo intento (HU-ST-04).
        if id(self) not in listas:
            listas.add(id(self))
            await barrera.wait()
        return await original(self, *args, **kwargs)

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", en_barrera)
    respuestas = await asyncio.wait_for(
        asyncio.gather(
            *(
                _accion(client, datos, reporte, accion, quien=quien, **cuerpo)
                for quien, cuerpo in envios[accion]
            )
        ),
        timeout=60,
    )

    assert sorted(r.status_code for r in respuestas) == [200, 409]
    assert await _cambios(reporte["id"]) == previos + 1
    ganador = envios[accion][[r.status_code for r in respuestas].index(200)][0]
    assert _pasos(await _detalle(client, datos, reporte))[-1][2] == datos.ids[ganador]


@pytest.mark.parametrize("accion", ["tomar", "estado", "solucion"])
async def test_si_falla_el_historial_no_cambia_el_estado(
    client, datos: _Datos, accion: str, monkeypatch
) -> None:
    reporte = await _reportar(client, datos)
    esperado = "PENDIENTE"
    if accion == "solucion":
        await _accion(client, datos, reporte, "tomar")
        esperado = "EN_ATENCION"
    previos = await _cambios(reporte["id"])
    original = SqlAlchemyIncidentRepository._cambiar

    async def autor_inexistente(self, *args, **kwargs):
        # La llave foránea hace fallar el guardado del historial.
        return await original(self, *args, **{**kwargs, "autor_id": 2_147_483_647})

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "_cambiar", autor_inexistente)
    cuerpos = {"tomar": {}, "estado": {"estado": "EN_ATENCION"}, "solucion": {"solucion": "x"}}
    response = await _accion(client, datos, reporte, accion, **cuerpos[accion])
    assert response.status_code == 409

    detalle = await _detalle(client, datos, reporte)
    assert detalle["estado"] == esperado
    assert detalle["solucion"] is None
    assert await _cambios(reporte["id"]) == previos


async def test_si_falla_el_historial_no_se_crea_el_reporte(datos: _Datos, monkeypatch) -> None:
    monkeypatch.setattr(
        "app.infrastructure.db.repositories.IncidenciaCambio",
        lambda **kwargs: IncidenciaCambio(**{**kwargs, "usuario_id": 2_147_483_647}),
    )
    from app.domain.enums import TipoIncidencia

    async with SessionLocal() as session:
        with pytest.raises(IntegrityError):
            await SqlAlchemyIncidentRepository(session).create(
                equipo_id=datos.equipo,
                reportada_por_id=datos.ids["alumno"],
                tipo=TipoIncidencia.RED,
                titulo="Red",
                descripcion="x",
                foto_url=None,
            )
    async with SessionLocal() as session:
        stmt = select(Incidencia.id).where(Incidencia.equipo_id == datos.equipo)
        assert (await session.execute(stmt)).all() == []


async def test_un_reintento_no_repite_la_creacion(client, datos: _Datos) -> None:
    reporte = await _reportar(client, datos, idempotencyKey="k")
    assert (await _reportar(client, datos, idempotencyKey="k"))["id"] == reporte["id"]
    assert await _cambios(reporte["id"]) == 1


async def test_solo_dueno_soporte_y_admin_ven_el_detalle(client, datos: _Datos) -> None:
    reporte = await _reportar(client, datos)
    ruta = f"{RUTA}/{reporte['id']}"

    for quien in ("alumno", "tecnico1", "admin"):
        assert (await client.get(ruta, headers=datos.cabeceras[quien])).status_code == 200
    ajeno = await client.get(ruta, headers=datos.cabeceras["otro"])
    assert ajeno.status_code == 403
    assert "Sin red" not in ajeno.text
    assert (await client.get(ruta)).status_code == 401


@pytest.mark.parametrize(("id_", "estado"), [("2147483647", 404), ("2147483648", 400), ("0", 400)])
async def test_detalle_inexistente_o_invalido(
    client, datos: _Datos, id_: str, estado: int
) -> None:
    response = await client.get(f"{RUTA}/{id_}", headers=datos.cabeceras["alumno"])
    assert response.status_code == estado


async def test_mis_reportes_solo_propios_y_del_mas_reciente_al_mas_antiguo(
    client, datos: _Datos
) -> None:
    propios = [await _reportar(client, datos, descripcion=f"r{i}") for i in range(3)]
    ajeno = await _reportar(client, datos, quien="otro")
    # Las fechas no siguen el orden de los ids.
    async with SessionLocal() as session:
        for reporte, horas in zip(propios, (2, 1, 3), strict=True):
            fila = await session.get(Incidencia, reporte["id"])
            assert fila is not None
            fila.creada_en = utcnow() - timedelta(hours=horas)
        await session.commit()

    async def lista(quien: str) -> list[int]:
        response = await client.get(f"{RUTA}/mis-reportes", headers=datos.cabeceras[quien])
        assert response.status_code == 200
        return [r["id"] for r in response.json()]

    assert await lista("alumno") == [propios[i]["id"] for i in (1, 0, 2)]
    assert await lista("otro") == [ajeno["id"]]
    tecnico = await client.get(f"{RUTA}/mis-reportes", headers=datos.cabeceras["tecnico1"])
    assert tecnico.status_code == 403


async def test_la_lista_refleja_el_estado_de_soporte(client, datos: _Datos) -> None:
    reporte = await _reportar(client, datos)

    async def en_lista() -> dict:
        response = await client.get(f"{RUTA}/mis-reportes", headers=datos.cabeceras["alumno"])
        [unico] = response.json()
        return unico

    assert (await en_lista())["estado"] == "PENDIENTE"
    await _accion(client, datos, reporte, "tomar")
    assert (await en_lista())["estado"] == "EN_ATENCION"
    await _accion(client, datos, reporte, "solucion", solucion="Listo")
    assert (await en_lista())["estado"] == "RESUELTA"
    assert (await en_lista())["folio"] == reporte["folio"]


async def test_borrar_al_tecnico_conserva_el_historial(client, datos: _Datos) -> None:
    reporte = await _reportar(client, datos)
    await _accion(client, datos, reporte, "tomar", quien="tecnico2")
    async with SessionLocal() as session:
        await session.execute(delete(Usuario).where(Usuario.id == datos.ids["tecnico2"]))
        await session.commit()

    historial = (await _detalle(client, datos, reporte))["historial"]
    assert [c["estadoNuevo"] for c in historial] == [
        EstadoIncidencia.PENDIENTE.value,
        EstadoIncidencia.EN_ATENCION.value,
    ]
    assert historial[1]["usuario"] is None
