"""HU-AL-03: un solo uso ACTIVO por alumno y por equipo, aun con peticiones simultáneas."""

import asyncio
from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time_ns

import pytest
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.application.services.usos_service import UsosService
from app.domain.entities import Usage
from app.domain.enums import EstadoUso
from app.domain.exceptions import ConflictError
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Uso, Usuario
from app.infrastructure.db.repositories import (
    SqlAlchemyEquipmentRepository,
    SqlAlchemyUsageRepository,
)
from app.infrastructure.db.session import SessionLocal, engine


@dataclass
class _Datos:
    alumnos: list[int]
    equipos: list[int]
    tokens: list[str]


class _UsosEnBarrera(SqlAlchemyUsageRepository):
    """Hace que todas las peticiones pasen las validaciones antes de insertar."""

    barrera: asyncio.Barrier | None = None

    async def create(
        self, *, alumno_id: int, equipo_id: int, idempotency_key: str | None = None
    ) -> Usage:
        if self.barrera is not None:
            await self.barrera.wait()
        return await super().create(
            alumno_id=alumno_id, equipo_id=equipo_id, idempotency_key=idempotency_key
        )


@pytest.fixture
async def datos() -> AsyncIterator[_Datos]:
    # Cada prueba usa su propio event loop: no se reutilizan conexiones del anterior.
    await engine.dispose()
    marca = time_ns()
    async with SessionLocal() as session:
        alumnos = list(
            (
                await session.execute(
                    select(Usuario.id)
                    .where(Usuario.username.in_(["alumno1", "alumno2"]))
                    .order_by(Usuario.username)
                )
            ).scalars()
        )
        await session.execute(
            update(Uso)
            .where(Uso.estado == EstadoUso.ACTIVO, Uso.alumno_id.in_(alumnos))
            .values(estado=EstadoUso.FINALIZADO, fin=utcnow())
        )
        equipos = [
            Equipo(
                codigo=f"UNICO-{marca}-{i}",
                nombre="Equipo concurrencia",
                ubicacion="Laboratorio E2E",
                qr_token=f"unico-{marca}-{i}",
            )
            for i in range(2)
        ]
        session.add_all(equipos)
        await session.commit()
        ids = [equipo.id for equipo in equipos]
        tokens = [equipo.qr_token for equipo in equipos]

    yield _Datos(alumnos=alumnos, equipos=ids, tokens=tokens)

    async with SessionLocal() as session:
        await session.execute(delete(Uso).where(Uso.equipo_id.in_(ids)))
        await session.execute(delete(Equipo).where(Equipo.id.in_(ids)))
        await session.commit()
    await engine.dispose()


async def _simultaneas(
    peticiones: list[tuple[int, str, str | None]],
) -> list[Usage | BaseException]:
    barrera = asyncio.Barrier(len(peticiones))

    async def _una(alumno_id: int, token: str, clave: str | None) -> Usage:
        async with SessionLocal() as session:
            usos = _UsosEnBarrera(session)
            usos.barrera = barrera
            service = UsosService(usos, SqlAlchemyEquipmentRepository(session))
            return await service.iniciar(token, alumno_id, clave)

    return await asyncio.wait_for(
        asyncio.gather(*(_una(*peticion) for peticion in peticiones), return_exceptions=True),
        timeout=20,
    )


async def _activos(datos: _Datos) -> int:
    async with SessionLocal() as session:
        total = await session.execute(
            select(func.count(Uso.id)).where(
                Uso.estado == EstadoUso.ACTIVO,
                or_(Uso.alumno_id.in_(datos.alumnos), Uso.equipo_id.in_(datos.equipos)),
            )
        )
        return total.scalar_one()


def _separar(
    resultados: list[Usage | BaseException],
) -> tuple[list[Usage], list[BaseException]]:
    return (
        [r for r in resultados if isinstance(r, Usage)],
        [r for r in resultados if isinstance(r, BaseException)],
    )


async def test_dos_alumnos_simultaneos_en_el_mismo_equipo(datos: _Datos) -> None:
    uno, dos = datos.alumnos
    token = datos.tokens[0]

    creados, errores = _separar(await _simultaneas([(uno, token, "a"), (dos, token, "b")]))

    assert len(creados) == 1
    assert len(errores) == 1
    assert isinstance(errores[0], ConflictError)
    assert "ya está en uso" in errores[0].message
    assert await _activos(datos) == 1


async def test_un_alumno_simultaneo_en_dos_equipos(datos: _Datos) -> None:
    alumno = datos.alumnos[0]

    creados, errores = _separar(
        await _simultaneas([(alumno, datos.tokens[0], "a"), (alumno, datos.tokens[1], "b")])
    )

    assert len(creados) == 1
    assert len(errores) == 1
    assert isinstance(errores[0], ConflictError)
    assert "Ya tiene un uso activo" in errores[0].message
    assert await _activos(datos) == 1


async def test_misma_clave_simultanea_devuelve_el_mismo_uso(datos: _Datos) -> None:
    alumno = datos.alumnos[0]

    creados, errores = _separar(await _simultaneas([(alumno, datos.tokens[0], "misma")] * 4))

    assert errores == []
    assert len({uso.id for uso in creados}) == 1
    assert await _activos(datos) == 1


async def test_al_finalizar_otro_alumno_puede_usar_el_equipo(datos: _Datos) -> None:
    uno, dos = datos.alumnos
    async with SessionLocal() as session:
        service = UsosService(
            SqlAlchemyUsageRepository(session), SqlAlchemyEquipmentRepository(session)
        )
        primero = await service.iniciar(datos.tokens[0], uno)
        await service.finalizar(primero.id, uno)
        segundo = await service.iniciar(datos.tokens[0], dos)

    assert segundo.id != primero.id
    assert await _activos(datos) == 1


async def test_la_base_rechaza_un_segundo_activo_aunque_se_salte_el_servicio(
    datos: _Datos,
) -> None:
    async with SessionLocal() as session:
        for alumno in datos.alumnos:
            session.add(
                Uso(
                    alumno_id=alumno,
                    equipo_id=datos.equipos[0],
                    inicio=utcnow(),
                    estado=EstadoUso.ACTIVO,
                )
            )
        with pytest.raises(IntegrityError):
            await session.commit()
