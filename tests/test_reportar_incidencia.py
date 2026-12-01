"""HU-AL-06: reporte de incidencias, validaciones, vinculación y folio."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from time import time_ns

import pytest
from sqlalchemy import delete, func, select

from app.api.deps import get_incidencias_service
from app.application.services.incidencias_service import IncidenciasService
from app.core.config import settings
from app.core.security import hash_password
from app.domain.entities import Incident
from app.domain.enums import EstadoIncidencia, Rol
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, Usuario
from app.infrastructure.db.repositories import (
    SqlAlchemyEquipmentRepository,
    SqlAlchemyIncidentRepository,
)
from app.infrastructure.db.session import SessionLocal, engine
from app.infrastructure.storage.local import LocalStorage
from app.main import app

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"


@dataclass
class _Datos:
    equipo: int
    equipo_baja: int
    alumnos: list[int]
    cabeceras: list[dict[str, str]]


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
    async with SessionLocal() as session:
        alumnos = [
            Usuario(
                username=f"inc-{marca}-{i}",
                password_hash=hash_password(CLAVE),
                full_name=f"Alumno incidencias {i}",
                rol=Rol.ALUMNO,
                activo=True,
            )
            for i in range(2)
        ]
        equipos = [
            Equipo(
                codigo=f"INC-{marca}-{i}",
                nombre="Equipo incidencias",
                ubicacion="Fila A",
                qr_token=f"inc-{marca}-{i}",
                activo=i == 0,
            )
            for i in range(2)
        ]
        session.add_all([*alumnos, *equipos])
        await session.commit()
        ids_alumnos = [alumno.id for alumno in alumnos]
        ids_equipos = [equipo.id for equipo in equipos]
        nombres = [alumno.username for alumno in alumnos]

    yield _Datos(
        equipo=ids_equipos[0],
        equipo_baja=ids_equipos[1],
        alumnos=ids_alumnos,
        cabeceras=[await _cabeceras(client, nombre) for nombre in nombres],
    )

    async with SessionLocal() as session:
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id.in_(ids_equipos)))
        await session.execute(delete(Equipo).where(Equipo.id.in_(ids_equipos)))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids_alumnos)))
        await session.commit()
    await engine.dispose()


async def _reportar(client, datos: _Datos, *, alumno: int = 0, files=None, **campos):
    cuerpo = {
        "equipoId": str(datos.equipo),
        "tipo": "HARDWARE",
        "descripcion": "La pantalla parpadea",
        **campos,
    }
    return await client.post(
        RUTA,
        headers=datos.cabeceras[alumno],
        data={campo: valor for campo, valor in cuerpo.items() if valor is not None},
        files=files,
    )


async def _guardadas(datos: _Datos) -> int:
    async with SessionLocal() as session:
        total = await session.scalar(
            select(func.count())
            .select_from(Incidencia)
            .where(Incidencia.equipo_id.in_([datos.equipo, datos.equipo_baja]))
        )
    return total or 0


@pytest.mark.parametrize(
    ("tipo", "titulo"),
    [
        ("HARDWARE", "Hardware"),
        ("SOFTWARE", "Software"),
        ("RED", "Red"),
        ("PERIFERICOS", "Periféricos"),
        ("OTRO", "Otro"),
    ],
)
async def test_crea_pendiente_vinculada_y_con_folio(
    client, datos: _Datos, tipo: str, titulo: str
) -> None:
    antes = utcnow()
    response = await _reportar(client, datos, tipo=tipo, descripcion="  No enciende  ")

    assert response.status_code == 200, response.text
    reporte = response.json()
    assert reporte["tipo"] == tipo
    assert reporte["titulo"] == titulo
    assert reporte["descripcion"] == "No enciende"
    assert reporte["estado"] == "PENDIENTE"
    assert reporte["equipoId"] == datos.equipo
    assert reporte["equipo"]["id"] == datos.equipo
    assert reporte["reportadaPorId"] == datos.alumnos[0]
    assert reporte["folio"] == f"INC-{antes.year}-{reporte['id']:04d}"
    async with SessionLocal() as session:
        fila = await session.get(Incidencia, reporte["id"])
        assert fila is not None
        assert antes <= fila.creada_en <= utcnow()


def test_el_folio_rellena_a_cuatro_digitos_sin_recortar() -> None:
    def folio(id_: int) -> str:
        fecha = datetime(2026, 11, 30)
        return Incident(
            id=id_,
            equipo_id=1,
            reportada_por_id=1,
            atendida_por_id=None,
            titulo="t",
            descripcion="d",
            foto_url=None,
            estado=EstadoIncidencia.PENDIENTE,
            solucion=None,
            creada_en=fecha,
            actualizada_en=fecha,
        ).folio

    assert folio(7) == "INC-2026-0007"
    assert folio(12345) == "INC-2026-12345"


async def test_cliente_anterior_solo_con_titulo_queda_como_otro(client, datos: _Datos) -> None:
    response = await _reportar(client, datos, tipo=None, titulo="Falla general")

    assert response.status_code == 200, response.text
    assert response.json()["tipo"] == "OTRO"
    assert response.json()["titulo"] == "Falla general"


@pytest.mark.parametrize(
    "campos",
    [
        {"tipo": None},
        {"tipo": None, "titulo": "   "},
        {"tipo": ""},
        {"tipo": "IMPRESORA"},
        {"descripcion": None},
        {"descripcion": ""},
        {"descripcion": "   \n  "},
        {"descripcion": "x" * 501},
        {"descripcion": "nulo\x00"},
        {"equipoId": None},
        {"equipoId": "abc"},
        {"equipoId": "0"},
        {"equipoId": "2147483648"},
        {"idempotencyKey": "k" * 129},
    ],
)
async def test_campos_invalidos_responden_400_y_no_guardan(
    client, datos: _Datos, campos: dict
) -> None:
    response = await _reportar(client, datos, **campos)

    assert response.status_code == 400, response.text
    assert await _guardadas(datos) == 0


async def test_acepta_500_caracteres(client, datos: _Datos) -> None:
    response = await _reportar(client, datos, descripcion="ñ" * 500)

    assert response.status_code == 200, response.text
    assert response.json()["descripcion"] == "ñ" * 500


@pytest.mark.parametrize("de_baja", [True, False])
async def test_equipo_de_baja_o_inexistente_responde_404(
    client, datos: _Datos, de_baja: bool
) -> None:
    equipo = datos.equipo_baja if de_baja else 2_147_483_647

    response = await _reportar(client, datos, equipoId=str(equipo))

    assert response.status_code == 404
    assert await _guardadas(datos) == 0


async def test_no_se_puede_reportar_a_nombre_de_otro(client, datos: _Datos) -> None:
    response = await _reportar(
        client,
        datos,
        reportadaPorId=str(datos.alumnos[1]),
        alumnoId=str(datos.alumnos[1]),
    )

    assert response.status_code == 200
    assert response.json()["reportadaPorId"] == datos.alumnos[0]


async def test_requiere_sesion_de_alumno(client, datos: _Datos) -> None:
    cuerpo = {"equipoId": str(datos.equipo), "tipo": "RED", "descripcion": "Sin red"}

    assert (await client.post(RUTA, data=cuerpo)).status_code == 401
    for username in ("soporte", "admin"):
        cabeceras = await _cabeceras(client, username)
        response = await client.post(RUTA, headers=cabeceras, data=cuerpo)
        assert response.status_code == 403
    assert await _guardadas(datos) == 0


async def test_reportes_simultaneos_tienen_folios_distintos(client, datos: _Datos) -> None:
    respuestas = await asyncio.gather(*(_reportar(client, datos) for _ in range(20)))

    assert {r.status_code for r in respuestas} == {200}
    assert len({r.json()["folio"] for r in respuestas}) == 20


async def test_reintento_con_la_misma_clave_devuelve_el_mismo_folio(
    client, datos: _Datos
) -> None:
    primero = await _reportar(client, datos, idempotencyKey="clave-1")
    async with SessionLocal() as session:
        equipo = await session.get(Equipo, datos.equipo)
        assert equipo is not None
        equipo.activo = False
        await session.commit()

    # Aunque el equipo se diera de baja entre tanto, el reporte ya existe.
    segundo = await _reportar(client, datos, idempotencyKey=" clave-1 ")

    assert primero.status_code == segundo.status_code == 200
    assert primero.json()["folio"] == segundo.json()["folio"]
    assert await _guardadas(datos) == 1


class _IncidenciasEnBarrera(SqlAlchemyIncidentRepository):
    """Hace que todos los reintentos pasen la búsqueda por clave antes de insertar."""

    barrera: asyncio.Barrier

    async def create(self, **kwargs) -> Incident:
        await self.barrera.wait()
        return await super().create(**kwargs)


async def test_reintentos_simultaneos_crean_un_solo_reporte(client, datos: _Datos) -> None:
    barrera = asyncio.Barrier(4)

    async def servicio() -> AsyncIterator[IncidenciasService]:
        async with SessionLocal() as session:
            repo = _IncidenciasEnBarrera(session)
            repo.barrera = barrera
            yield IncidenciasService(repo, SqlAlchemyEquipmentRepository(session), LocalStorage())

    app.dependency_overrides[get_incidencias_service] = servicio
    try:
        respuestas = await asyncio.wait_for(
            asyncio.gather(
                *(_reportar(client, datos, idempotencyKey="simultanea") for _ in range(4))
            ),
            timeout=15,
        )
    finally:
        app.dependency_overrides.clear()

    assert {r.status_code for r in respuestas} == {200}
    assert len({r.json()["folio"] for r in respuestas}) == 1
    assert await _guardadas(datos) == 1


async def test_la_misma_clave_en_dos_alumnos_son_dos_reportes(client, datos: _Datos) -> None:
    uno = await _reportar(client, datos, idempotencyKey="comun")
    otro = await _reportar(client, datos, alumno=1, idempotencyKey="comun")

    assert uno.json()["folio"] != otro.json()["folio"]
    assert otro.json()["reportadaPorId"] == datos.alumnos[1]
    assert await _guardadas(datos) == 2


async def test_clave_vacia_equivale_a_no_enviarla(client, datos: _Datos) -> None:
    for _ in range(2):
        assert (await _reportar(client, datos, idempotencyKey="  ")).status_code == 200

    assert await _guardadas(datos) == 2


async def test_un_reporte_rechazado_no_guarda_la_foto(client, datos: _Datos) -> None:
    carpeta = settings.upload_path / "incidencias"
    antes = set(carpeta.glob("*")) if carpeta.exists() else set()

    response = await _reportar(
        client, datos, descripcion="   ", files={"foto": ("f.png", b"x", "image/png")}
    )

    assert response.status_code == 400
    assert (set(carpeta.glob("*")) if carpeta.exists() else set()) == antes


async def test_el_folio_y_el_tipo_coinciden_en_las_consultas(client, datos: _Datos) -> None:
    creado = (await _reportar(client, datos, tipo="RED")).json()
    soporte = await _cabeceras(client, "soporte")

    mios = (await client.get(f"{RUTA}/mis-reportes", headers=datos.cabeceras[0])).json()
    pendientes = (
        await client.get(f"{RUTA}?estado=PENDIENTE&equipoId={datos.equipo}", headers=soporte)
    ).json()
    otro = (await client.get(f"{RUTA}/mis-reportes", headers=datos.cabeceras[1])).json()

    assert [(r["folio"], r["tipo"]) for r in mios] == [(creado["folio"], "RED")]
    assert [(r["folio"], r["tipo"]) for r in pendientes] == [(creado["folio"], "RED")]
    assert otro == []
