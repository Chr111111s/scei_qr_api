"""HU-AD-03: un técnico dado de baja no se queda con incidencias abiertas.

Sus incidencias en atención vuelven a Pendiente, sin técnico, con el motivo en el historial,
y se avisa a los demás técnicos para que otro las tome.
"""

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from time import time_ns

import pytest
from sqlalchemy import delete, select

from app.api import deps
from app.application.services.avisos_service import aviso_disponible
from app.application.services.usuarios_service import UsuariosService
from app.core.security import hash_password
from app.domain.entities import Equipment, Incident, User
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.domain.ports.push import AvisoPush
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Usuario
from app.infrastructure.db.session import SessionLocal, engine
from app.infrastructure.notifications.despacho import DespachoPush
from app.main import app

CLAVE = "Password123!"
INC = "/api/v1/incidencias"
USR = "/api/v1/usuarios"


@dataclass
class _Push:
    avisos: list[AvisoPush] = field(default_factory=list)

    async def enviar(self, avisos: Sequence[AvisoPush]) -> list[str]:
        self.avisos.extend(avisos)
        return []


@dataclass
class _Datos:
    marca: str
    ids: dict[str, int]
    cab: dict[str, dict[str, str]]
    equipo: int
    push: _Push
    incidencias: list[int] = field(default_factory=list)


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    perfiles = {
        "ana": Rol.ALUMNO,
        "t1": Rol.SOPORTE,
        "t2": Rol.SOPORTE,
        "t3": Rol.SOPORTE,
        "admin": Rol.ADMIN,
    }
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"baja-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre.upper()}",
                correo=f"baja-{marca}-{nombre}@uni.mx" if rol == Rol.SOPORTE else None,
                rol=rol,
                activo=True,
                fcm_token=f"tok-{marca}-{nombre}",
            )
            for nombre, rol in perfiles.items()
        }
        equipo = Equipo(
            codigo=f"BJ-{marca}",
            nombre="Equipo",
            ubicacion="Fila A",
            laboratorio=f"Lab {marca}",
            qr_token=f"bj-{marca}",
        )
        session.add_all([*usuarios.values(), equipo])
        await session.commit()
        ids = {n: u.id for n, u in usuarios.items()}
        equipo_id = equipo.id
    cab = {}
    for nombre in perfiles:
        r = await client.post(
            "/api/v1/auth/login",
            json={"username": f"baja-{marca}-{nombre}", "password": CLAVE},
        )
        assert r.status_code == 200, r.text
        cab[nombre] = {"Authorization": f"Bearer {r.json()['accessToken']}"}
    push = _Push()
    app.dependency_overrides[deps.get_despacho] = lambda: DespachoPush(
        push, deps._limpiar_tokens, en_segundo_plano=False
    )
    d = _Datos(marca, ids, cab, equipo_id, push)
    try:
        yield d
    finally:
        app.dependency_overrides.pop(deps.get_despacho, None)
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
            await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
            await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
            await session.commit()


async def _reportar(client, d: _Datos, titulo: str) -> int:
    r = await client.post(
        INC,
        headers=d.cab["ana"],
        data={
            "equipoId": str(d.equipo),
            "tipo": "HARDWARE",
            "titulo": titulo,
            "descripcion": "No enciende",
        },
    )
    assert r.status_code == 200, r.text
    d.incidencias.append(r.json()["id"])
    return r.json()["id"]


async def _tomar(client, d: _Datos, inc: int, quien: str) -> None:
    r = await client.patch(f"{INC}/{inc}/tomar", headers=d.cab[quien])
    assert r.status_code == 200, r.text


async def _resolver(client, d: _Datos, inc: int, quien: str):
    return await client.patch(
        f"{INC}/{inc}/solucion", headers=d.cab[quien], json={"solucion": "Se cambió la fuente"}
    )


async def _escenario(client, d: _Datos) -> tuple[int, int, int, int]:
    """t1 atiende dos y ya resolvió una; t2 atiende otra."""
    a, b, c, otra = [await _reportar(client, d, f"Falla {n}") for n in "abcd"]
    for inc in (a, b, c):
        await _tomar(client, d, inc, "t1")
    r = await _resolver(client, d, c, "t1")
    assert r.status_code == 200, r.text
    await _tomar(client, d, otra, "t2")
    d.push.avisos.clear()
    return a, b, c, otra


async def _detalle(client, d: _Datos, inc: int, quien: str = "admin") -> dict:
    r = await client.get(f"{INC}/{inc}", headers=d.cab[quien])
    assert r.status_code == 200, r.text
    return r.json()


async def _baja(client, d: _Datos, quien: str, **cuerpo):
    return await client.patch(
        f"{USR}/{d.ids[quien]}", headers=d.cab["admin"], json=cuerpo or {"activo": False}
    )


def _liberaciones(detalle: dict) -> list[dict]:
    return [
        c
        for c in detalle["historial"]
        if c["estadoAnterior"] == "EN_ATENCION" and c["estadoNuevo"] == "PENDIENTE"
    ]


async def test_desactivar_libera_sus_incidencias_en_atencion(client, datos) -> None:
    a, b, c, otra = await _escenario(client, datos)

    r = await _baja(client, datos, "t1")
    assert r.status_code == 200, r.text
    assert r.json()["activo"] is False
    assert r.json()["incidenciasLiberadas"] == 2

    for inc in (a, b):
        detalle = await _detalle(client, datos, inc)
        assert detalle["estado"] == "PENDIENTE"
        assert detalle["atendidaPor"] is None
        (cambio,) = _liberaciones(detalle)
        assert cambio["motivo"] == "El técnico Persona T1 fue dado de baja"
        assert cambio["usuario"]["id"] == datos.ids["admin"]
        assert detalle["historial"][-1] == cambio
    # La resuelta conserva quién la atendió; la de otro técnico no cambia.
    resuelta = await _detalle(client, datos, c)
    assert resuelta["estado"] == "RESUELTA"
    assert resuelta["atendidaPor"]["id"] == datos.ids["t1"]
    assert _liberaciones(resuelta) == []
    ajena = await _detalle(client, datos, otra)
    assert ajena["estado"] == "EN_ATENCION"
    assert ajena["atendidaPor"]["id"] == datos.ids["t2"]


@pytest.mark.parametrize("rol", ["ALUMNO", "ADMIN"])
async def test_quitarle_el_rol_de_soporte_tambien_libera(client, datos, rol) -> None:
    a, b, _c, _otra = await _escenario(client, datos)
    r = await _baja(client, datos, "t1", rol=rol)
    assert r.status_code == 200, r.text
    assert r.json()["incidenciasLiberadas"] == 2
    for inc in (a, b):
        (cambio,) = _liberaciones(await _detalle(client, datos, inc))
        assert cambio["motivo"] == "Persona T1 dejó de ser técnico de soporte"


async def test_editar_sin_darlo_de_baja_no_libera(client, datos) -> None:
    a, *_ = await _escenario(client, datos)
    r = await _baja(client, datos, "t1", fullName="Otro Nombre", activo=True, rol="SOPORTE")
    assert r.status_code == 200, r.text
    assert r.json()["incidenciasLiberadas"] == 0
    assert (await _detalle(client, datos, a))["estado"] == "EN_ATENCION"
    assert datos.push.avisos == []


@pytest.mark.parametrize("quien", ["ana", "admin"])
async def test_desactivar_a_otro_rol_no_toca_incidencias(client, datos, quien) -> None:
    a, *_ = await _escenario(client, datos)
    async with SessionLocal() as session:
        # Por si un dato viejo quedó con un alumno o admin como responsable.
        fila = await session.get(Incidencia, a)
        fila.atendida_por_id = datos.ids[quien]
        await session.commit()
    r = await _baja(client, datos, quien)
    assert r.status_code == 200, r.text
    assert r.json()["incidenciasLiberadas"] == 0
    assert (await _detalle(client, datos, a, "t2"))["estado"] == "EN_ATENCION"


async def test_repetir_la_baja_no_duplica(client, datos) -> None:
    a, *_ = await _escenario(client, datos)
    assert (await _baja(client, datos, "t1")).json()["incidenciasLiberadas"] == 2
    avisos = len(datos.push.avisos)
    segunda = await _baja(client, datos, "t1")
    assert segunda.status_code == 200
    assert segunda.json()["incidenciasLiberadas"] == 0
    assert len(_liberaciones(await _detalle(client, datos, a))) == 1
    assert len(datos.push.avisos) == avisos


async def test_reactivar_no_le_devuelve_nada(client, datos) -> None:
    a, *_ = await _escenario(client, datos)
    await _baja(client, datos, "t1")
    r = await _baja(client, datos, "t1", activo=True)
    assert r.status_code == 200
    assert r.json()["incidenciasLiberadas"] == 0
    detalle = await _detalle(client, datos, a)
    assert detalle["estado"] == "PENDIENTE"
    assert detalle["atendidaPor"] is None


async def test_otro_tecnico_la_toma_y_la_resuelve(client, datos) -> None:
    a, *_ = await _escenario(client, datos)
    await _baja(client, datos, "t1")
    await _tomar(client, datos, a, "t2")
    r = await _resolver(client, datos, a, "t2")
    assert r.status_code == 200, r.text
    detalle = await _detalle(client, datos, a)
    assert detalle["estado"] == "RESUELTA"
    assert detalle["atendidaPor"]["id"] == datos.ids["t2"]
    estados = [(c["estadoAnterior"], c["estadoNuevo"]) for c in detalle["historial"]]
    assert estados == [
        (None, "PENDIENTE"),
        ("PENDIENTE", "EN_ATENCION"),
        ("EN_ATENCION", "PENDIENTE"),
        ("PENDIENTE", "EN_ATENCION"),
        ("EN_ATENCION", "RESUELTA"),
    ]
    # Los cambios normales no llevan motivo.
    assert [c["motivo"] for c in detalle["historial"]].count(None) == 4


async def test_el_tecnico_dado_de_baja_ya_no_la_resuelve(client, datos) -> None:
    a, *_ = await _escenario(client, datos)
    await _baja(client, datos, "t1")
    assert (await _resolver(client, datos, a, "t1")).status_code == 401


async def test_avisa_a_los_tecnicos_activos_y_no_al_alumno(client, datos) -> None:
    a, b, *_ = await _escenario(client, datos)
    await _baja(client, datos, "t1")
    destinos = sorted((x.token, x.datos["incidenciaId"]) for x in datos.push.avisos)
    tecnicos = [f"tok-{datos.marca}-t2", f"tok-{datos.marca}-t3"]
    assert [t for t, _ in destinos if t.startswith(f"tok-{datos.marca}-")] == sorted(tecnicos * 2)
    propios = [x for x in datos.push.avisos if x.token.startswith(f"tok-{datos.marca}-")]
    assert {x.datos["incidenciaId"] for x in propios} == {str(a), str(b)}
    assert all(x.titulo.endswith("disponible de nuevo") for x in propios)
    assert all(x.datos["tipo"] == "incidencia" for x in propios)
    assert f"tok-{datos.marca}-ana" not in {x.token for x in datos.push.avisos}
    assert f"tok-{datos.marca}-t1" not in {x.token for x in datos.push.avisos}


async def test_si_el_aviso_falla_la_baja_igual_se_guarda(client, datos) -> None:
    a, *_ = await _escenario(client, datos)

    class _Falla:
        async def incidencia_disponible(self, incidencia):
            raise RuntimeError("FCM caído")

    app.dependency_overrides[deps.get_avisos] = _Falla
    try:
        r = await _baja(client, datos, "t1")
    finally:
        app.dependency_overrides.pop(deps.get_avisos, None)
    assert r.status_code == 200, r.text
    assert r.json()["incidenciasLiberadas"] == 2
    assert (await _detalle(client, datos, a))["estado"] == "PENDIENTE"


async def test_el_motivo_lo_ven_los_tres_roles(client, datos) -> None:
    a, *_ = await _escenario(client, datos)
    await _baja(client, datos, "t1")
    for quien in ("ana", "t2", "admin"):
        (cambio,) = _liberaciones(await _detalle(client, datos, a, quien))
        assert cambio["motivo"] == "El técnico Persona T1 fue dado de baja"


async def test_resolver_y_dar_de_baja_a_la_vez_deja_un_solo_resultado(client, datos) -> None:
    for _ in range(4):
        inc = await _reportar(client, datos, "Carrera")
        async with SessionLocal() as session:
            await session.execute(
                Usuario.__table__.update()
                .where(Usuario.id == datos.ids["t1"])
                .values(activo=True, rol=Rol.SOPORTE)
            )
            await session.commit()
        await _tomar(client, datos, inc, "t1")
        resolver, baja = await asyncio.gather(
            _resolver(client, datos, inc, "t1"), _baja(client, datos, "t1")
        )
        assert baja.status_code == 200, baja.text
        detalle = await _detalle(client, datos, inc)
        if detalle["estado"] == "RESUELTA":
            assert resolver.status_code == 200
            assert baja.json()["incidenciasLiberadas"] == 0
            assert detalle["atendidaPor"]["id"] == datos.ids["t1"]
        else:
            assert detalle["estado"] == "PENDIENTE"
            assert detalle["atendidaPor"] is None
            assert resolver.status_code in (401, 403, 409)
            assert baja.json()["incidenciasLiberadas"] == 1


# --- Unidad -------------------------------------------------------------------------


def _user(**cambios) -> User:
    base = dict(
        id=1,
        username="t",
        password_hash="x",
        full_name="Juan Pérez",
        rol=Rol.SOPORTE,
        activo=True,
        fcm_token=None,
        created_at=datetime(2026, 1, 1),
    )
    return User(**{**base, **cambios})


@pytest.mark.parametrize(
    ("usuario", "valores", "esperado"),
    [
        (_user(), {"activo": False}, "El técnico Juan Pérez fue dado de baja"),
        (_user(), {"rol": Rol.ALUMNO}, "Juan Pérez dejó de ser técnico de soporte"),
        (_user(), {"rol": Rol.ADMIN, "activo": False}, "El técnico Juan Pérez fue dado de baja"),
        (_user(activo=False), {}, "El técnico Juan Pérez fue dado de baja"),
        (_user(), {"full_name": "Otro"}, None),
        (_user(), {"activo": True, "rol": Rol.SOPORTE}, None),
        (_user(rol=Rol.ALUMNO), {"activo": False}, None),
        (_user(rol=Rol.ADMIN), {"rol": Rol.ALUMNO}, None),
    ],
)
def test_motivo_para_liberar(usuario, valores, esperado) -> None:
    assert UsuariosService._motivo_para_liberar(usuario, valores) == esperado


def test_aviso_disponible() -> None:
    incidencia = Incident(
        id=7,
        equipo_id=1,
        reportada_por_id=2,
        atendida_por_id=None,
        tipo=TipoIncidencia.RED,
        titulo="Sin internet",
        descripcion="x",
        foto_url=None,
        estado=EstadoIncidencia.PENDIENTE,
        solucion=None,
        creada_en=datetime(2026, 3, 1),
        actualizada_en=datetime(2026, 3, 1),
        equipo=Equipment(
            id=1,
            codigo="LAB-PC-07",
            nombre="PC",
            descripcion=None,
            ubicacion="Fila B",
            laboratorio="Lab 2",
            qr_token="q",
            activo=True,
            created_at=datetime(2026, 1, 1),
        ),
    )
    aviso = aviso_disponible(incidencia, _user(id=9, fcm_token="tok"))
    assert aviso.token == "tok"
    assert aviso.titulo == "Incidencia INC-2026-0007 disponible de nuevo"
    assert aviso.cuerpo == "LAB-PC-07 · Lab 2 — Red: Sin internet"
    assert aviso.datos == {"tipo": "incidencia", "incidenciaId": "7", "usuarioId": "9"}


# --- Migración ----------------------------------------------------------------------


def _alembic(*args: str) -> None:
    r = subprocess.run(
        [sys.executable, "-m", "alembic", *args], capture_output=True, text=True, timeout=120
    )
    assert r.returncode == 0, r.stderr


async def test_la_migracion_libera_las_que_ya_estaban_atoradas(datos) -> None:
    async with SessionLocal() as session:
        inactivo = await session.get(Usuario, datos.ids["t1"])
        inactivo.activo = False
        ya_no_soporte = await session.get(Usuario, datos.ids["t3"])
        ya_no_soporte.rol = Rol.ALUMNO
        filas = {
            nombre: Incidencia(
                equipo_id=datos.equipo,
                reportada_por_id=datos.ids["ana"],
                atendida_por_id=tecnico,
                titulo=nombre,
                descripcion="x",
                estado=estado,
            )
            for nombre, tecnico, estado in (
                ("inactivo", datos.ids["t1"], EstadoIncidencia.EN_ATENCION),
                ("sin tecnico", None, EstadoIncidencia.EN_ATENCION),
                ("ya no soporte", datos.ids["t3"], EstadoIncidencia.EN_ATENCION),
                ("activo", datos.ids["t2"], EstadoIncidencia.EN_ATENCION),
                ("resuelta", datos.ids["t1"], EstadoIncidencia.RESUELTA),
            )
        }
        session.add_all(filas.values())
        await session.commit()
        ids = {n: f.id for n, f in filas.items()}
    await engine.dispose()

    try:
        _alembic("downgrade", "0009_usuario_sesion_version")
    finally:
        _alembic("upgrade", "head")
    await engine.dispose()

    async with SessionLocal() as session:
        estado = {n: (await session.get(Incidencia, i)).estado for n, i in ids.items()}
        cambios = (
            (
                await session.execute(
                    select(IncidenciaCambio).where(IncidenciaCambio.incidencia_id.in_(ids.values()))
                )
            )
            .scalars()
            .all()
        )
    assert estado == {
        "inactivo": EstadoIncidencia.PENDIENTE,
        "sin tecnico": EstadoIncidencia.PENDIENTE,
        "ya no soporte": EstadoIncidencia.PENDIENTE,
        "activo": EstadoIncidencia.EN_ATENCION,
        "resuelta": EstadoIncidencia.RESUELTA,
    }
    liberadas = {c.incidencia_id: c for c in cambios}
    assert set(liberadas) == {ids["inactivo"], ids["sin tecnico"], ids["ya no soporte"]}
    for c in liberadas.values():
        assert (c.estado_anterior, c.estado_nuevo) == (
            EstadoIncidencia.EN_ATENCION,
            EstadoIncidencia.PENDIENTE,
        )
        assert c.motivo == "Técnico dado de baja"
        assert c.usuario_id is None
        assert abs((utcnow() - c.creado_en).total_seconds()) < 120
