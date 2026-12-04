"""HU-AL-04: los usos que el alumno olvida finalizar no se quedan abiertos para siempre.

Se cierran solos al cumplir el máximo, el administrador puede finalizarlos, y la baja del
equipo o del alumno cierra el uso activo. Se guarda quién lo cerró.
"""

import asyncio
import subprocess
import sys
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import timedelta
from time import time_ns

import pytest
from pydantic import ValidationError
from sqlalchemy import delete, text

from app import main
from app.api import deps
from app.application.services.avisos_service import aviso_uso_cerrado
from app.application.services.usos_service import horas_texto
from app.core.config import Settings
from app.core.security import hash_password
from app.domain.entities import Usage, User
from app.domain.enums import CierreUso, EstadoUso, Rol
from app.domain.ports.push import AvisoPush
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine
from app.infrastructure.notifications.despacho import DespachoPush
from app.main import app

CLAVE = "Password123!"
USOS = "/api/v1/usos"
OTRA_VEZ = "Si sigues en el equipo, escanea su QR de nuevo."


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
    equipos: dict[str, int]
    qr: dict[str, str]
    codigos: dict[str, str]
    push: _Push


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    perfiles = {"ana": Rol.ALUMNO, "beto": Rol.ALUMNO, "sop": Rol.SOPORTE, "admin": Rol.ADMIN}
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"cierre-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre.upper()}",
                correo=f"cierre-{marca}-{nombre}@uni.mx" if rol == Rol.SOPORTE else None,
                rol=rol,
                activo=True,
                fcm_token=f"tok-{marca}-{nombre}",
            )
            for nombre, rol in perfiles.items()
        }
        equipos = {
            nombre: Equipo(
                codigo=f"CU-{marca}-{nombre}",
                nombre="Equipo",
                ubicacion="Fila A",
                laboratorio=f"Lab {marca}",
                qr_token=f"cu-{marca}-{nombre}",
            )
            for nombre in ("e1", "e2")
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.commit()
        ids = {n: u.id for n, u in usuarios.items()}
        equipo_ids = {n: e.id for n, e in equipos.items()}
    cab = {}
    for nombre in perfiles:
        r = await client.post(
            "/api/v1/auth/login",
            json={"username": f"cierre-{marca}-{nombre}", "password": CLAVE},
        )
        assert r.status_code == 200, r.text
        cab[nombre] = {"Authorization": f"Bearer {r.json()['accessToken']}"}
    push = _Push()
    app.dependency_overrides[deps.get_despacho] = lambda: DespachoPush(
        push, deps._limpiar_tokens, en_segundo_plano=False
    )
    d = _Datos(
        marca,
        ids,
        cab,
        equipo_ids,
        {n: f"cu-{marca}-{n}" for n in equipo_ids},
        {n: f"CU-{marca}-{n}" for n in equipo_ids},
        push,
    )
    try:
        yield d
    finally:
        app.dependency_overrides.pop(deps.get_despacho, None)
        app.dependency_overrides.pop(deps.get_avisos_usos, None)
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Uso).where(Uso.equipo_id.in_(equipo_ids.values())))
            await session.execute(delete(Equipo).where(Equipo.id.in_(equipo_ids.values())))
            await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
            await session.commit()


async def _iniciar(client, d: _Datos, quien: str, equipo: str):
    return await client.post(USOS, headers=d.cab[quien], json={"qrToken": d.qr[equipo]})


async def _uso_activo(client, d: _Datos, quien: str, equipo: str) -> int:
    r = await _iniciar(client, d, quien, equipo)
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _envejecer(uso_id: int, antiguedad: timedelta) -> None:
    async with SessionLocal() as session:
        fila = await session.get(Uso, uso_id)
        fila.inicio = utcnow() - antiguedad
        await session.commit()


async def _fila(uso_id: int) -> Uso:
    async with SessionLocal() as session:
        fila = await session.get(Uso, uso_id)
        assert fila is not None
        return fila


def _avisos_para(d: _Datos, quien: str) -> list[AvisoPush]:
    return [a for a in d.push.avisos if a.token == f"tok-{d.marca}-{quien}"]


async def test_un_uso_vencido_se_cierra_al_cumplir_el_maximo(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(uso, timedelta(hours=5))

    r = await client.get(f"{USOS}/mis-registros", headers=datos.cab["ana"])

    assert r.status_code == 200, r.text
    (registro,) = [u for u in r.json() if u["id"] == uso]
    assert registro["estado"] == "FINALIZADO"
    assert registro["cierre"] == "AUTOMATICO"
    fila = await _fila(uso)
    assert fila.fin == fila.inicio + timedelta(hours=4)
    assert fila.cerrado_por_id is None
    (aviso,) = _avisos_para(datos, "ana")
    assert aviso.titulo == f"Tu uso de {datos.codigos['e1']} se cerró automáticamente"
    assert aviso.cuerpo == f"Pasaron 4 horas sin finalizarlo. {OTRA_VEZ}"
    assert aviso.datos == {"tipo": "uso", "usoId": str(uso), "usuarioId": str(datos.ids["ana"])}


async def test_antes_del_maximo_sigue_activo(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(uso, timedelta(hours=4) - timedelta(minutes=1))

    r = await client.get(f"{USOS}/mis-registros", headers=datos.cab["ana"])

    (registro,) = [u for u in r.json() if u["id"] == uso]
    assert registro["estado"] == "ACTIVO"
    assert registro["cierre"] is None and registro["fin"] is None
    assert _avisos_para(datos, "ana") == []


async def test_un_uso_olvidado_no_bloquea_al_alumno(client, datos) -> None:
    viejo = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(viejo, timedelta(hours=5))

    r = await _iniciar(client, datos, "ana", "e2")

    assert r.status_code == 200, r.text
    assert r.json()["estado"] == "ACTIVO"
    assert (await _fila(viejo)).cierre == CierreUso.AUTOMATICO


async def test_un_uso_olvidado_no_bloquea_el_equipo(client, datos) -> None:
    viejo = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(viejo, timedelta(hours=5))

    r = await _iniciar(client, datos, "beto", "e1")

    assert r.status_code == 200, r.text
    assert (await _fila(viejo)).cierre == CierreUso.AUTOMATICO


async def test_sin_vencer_el_equipo_sigue_ocupado(client, datos) -> None:
    await _uso_activo(client, datos, "ana", "e1")

    r = await _iniciar(client, datos, "beto", "e1")

    assert r.status_code == 409


async def test_el_alumno_finaliza_y_queda_registrado(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")

    r = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"])

    assert r.status_code == 200, r.text
    assert r.json()["cierre"] == "ALUMNO"
    assert "cerradoPor" not in r.json()
    assert (await _fila(uso)).cerrado_por_id == datos.ids["ana"]
    otra = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"])
    assert otra.status_code == 409
    assert otra.json()["message"] == "El uso ya fue finalizado"
    assert datos.push.avisos == []


async def test_finalizar_uno_vencido_dice_que_se_cerro_solo(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(uso, timedelta(hours=6))

    r = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"])

    assert r.status_code == 409
    assert r.json()["message"] == "El uso se cerró automáticamente al cumplir 4 horas."
    fila = await _fila(uso)
    assert fila.fin == fila.inicio + timedelta(hours=4)


async def test_el_admin_finaliza_un_uso_olvidado(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")

    r = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["admin"])

    assert r.status_code == 200, r.text
    cuerpo = r.json()
    assert cuerpo["estado"] == "FINALIZADO" and cuerpo["fin"] is not None
    assert cuerpo["cierre"] == "ADMIN"
    assert cuerpo["cerradoPor"]["id"] == datos.ids["admin"]
    assert cuerpo["alumno"]["id"] == datos.ids["ana"]
    (aviso,) = _avisos_para(datos, "ana")
    assert aviso.titulo == f"Administración finalizó tu uso de {datos.codigos['e1']}"
    assert aviso.cuerpo == f"Lo finalizó administración. {OTRA_VEZ}"

    tarde = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"])
    assert tarde.status_code == 409
    assert tarde.json()["message"] == "Administración ya finalizó este uso."
    assert (await _iniciar(client, datos, "beto", "e1")).status_code == 200


async def test_el_admin_no_finaliza_dos_veces(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"])

    r = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["admin"])

    assert r.status_code == 409
    assert r.json()["message"] == "El uso ya fue finalizado"
    assert (await _fila(uso)).cierre == CierreUso.ALUMNO


async def test_el_admin_y_un_uso_inexistente(client, datos) -> None:
    r = await client.patch(f"{USOS}/2147483000/finalizar", headers=datos.cab["admin"])
    assert r.status_code == 404


async def test_solo_el_alumno_del_uso_o_el_admin(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")

    soporte = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["sop"])
    otro = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["beto"])

    assert soporte.status_code == 403
    assert otro.status_code == 403
    assert (await _fila(uso)).estado == EstadoUso.ACTIVO


async def test_la_baja_del_equipo_cierra_su_uso(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    ajeno = await _uso_activo(client, datos, "beto", "e2")

    editar = await client.patch(
        f"/api/v1/equipos/{datos.equipos['e1']}",
        headers=datos.cab["admin"],
        json={"nombre": "Otro nombre"},
    )
    assert editar.status_code == 200, editar.text
    assert (await _fila(uso)).estado == EstadoUso.ACTIVO

    r = await client.patch(
        f"/api/v1/equipos/{datos.equipos['e1']}",
        headers=datos.cab["admin"],
        json={"activo": False},
    )

    assert r.status_code == 200, r.text
    assert r.json()["activo"] is False
    fila = await _fila(uso)
    assert fila.estado == EstadoUso.FINALIZADO
    assert fila.cierre == CierreUso.ADMIN
    assert fila.cerrado_por_id == datos.ids["admin"]
    (aviso,) = _avisos_para(datos, "ana")
    assert aviso.titulo == f"Administración finalizó tu uso de {datos.codigos['e1']}"
    assert aviso.cuerpo == "El equipo fue dado de baja."
    assert (await _fila(ajeno)).estado == EstadoUso.ACTIVO


async def test_la_baja_de_un_equipo_libre_no_avisa(client, datos) -> None:
    r = await client.patch(
        f"/api/v1/equipos/{datos.equipos['e2']}",
        headers=datos.cab["admin"],
        json={"activo": False},
    )

    assert r.status_code == 200, r.text
    assert datos.push.avisos == []


@pytest.mark.parametrize("cambio", [{"activo": False}, {"rol": "ADMIN"}])
async def test_la_baja_del_alumno_cierra_su_uso(client, datos, cambio) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    ajeno = await _uso_activo(client, datos, "beto", "e2")

    editar = await client.patch(
        f"/api/v1/usuarios/{datos.ids['ana']}",
        headers=datos.cab["admin"],
        json={"fullName": "Ana Nueva"},
    )
    assert editar.status_code == 200, editar.text
    assert (await _fila(uso)).estado == EstadoUso.ACTIVO

    r = await client.patch(
        f"/api/v1/usuarios/{datos.ids['ana']}", headers=datos.cab["admin"], json=cambio
    )

    assert r.status_code == 200, r.text
    fila = await _fila(uso)
    assert fila.estado == EstadoUso.FINALIZADO
    assert fila.cierre == CierreUso.ADMIN
    assert fila.cerrado_por_id == datos.ids["admin"]
    assert (await _fila(ajeno)).estado == EstadoUso.ACTIVO


async def test_el_historial_dice_como_se_cerro(client, datos) -> None:
    del datos.push.avisos[:]
    propio = await _uso_activo(client, datos, "ana", "e1")
    await client.patch(f"{USOS}/{propio}/finalizar", headers=datos.cab["ana"])
    por_admin = await _uso_activo(client, datos, "ana", "e1")
    await client.patch(f"{USOS}/{por_admin}/finalizar", headers=datos.cab["admin"])
    vencido = await _uso_activo(client, datos, "beto", "e2")
    await _envejecer(vencido, timedelta(hours=9))
    en_curso = await _uso_activo(client, datos, "beto", "e2")

    r = await client.get(
        f"{USOS}/historial",
        headers=datos.cab["admin"],
        params={"laboratorio": f"Lab {datos.marca}"},
    )

    assert r.status_code == 200, r.text
    por_id = {u["id"]: u for u in r.json()["items"]}
    assert por_id[propio]["cierre"] == "ALUMNO"
    assert por_id[propio]["cerradoPor"]["id"] == datos.ids["ana"]
    assert por_id[por_admin]["cierre"] == "ADMIN"
    assert por_id[por_admin]["cerradoPor"]["id"] == datos.ids["admin"]
    assert por_id[vencido]["cierre"] == "AUTOMATICO"
    assert por_id[vencido]["cerradoPor"] is None
    assert por_id[en_curso]["cierre"] is None and por_id[en_curso]["fin"] is None


async def test_el_historial_cierra_los_vencidos_al_consultarse(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(uso, timedelta(hours=5))

    r = await client.get(
        f"{USOS}/historial", headers=datos.cab["admin"], params={"equipoId": datos.equipos["e1"]}
    )

    assert r.status_code == 200, r.text
    (registro,) = r.json()["items"]
    assert registro["id"] == uso
    assert registro["estado"] == "FINALIZADO" and registro["cierre"] == "AUTOMATICO"
    assert len(_avisos_para(datos, "ana")) == 1


async def test_alumno_y_admin_a_la_vez_gana_uno(client, datos) -> None:
    for _ in range(3):
        uso = await _uso_activo(client, datos, "ana", "e1")
        alumno, admin = await asyncio.gather(
            client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"]),
            client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["admin"]),
        )
        assert sorted([alumno.status_code, admin.status_code]) == [200, 409]
        ganador = alumno if alumno.status_code == 200 else admin
        fila = await _fila(uso)
        assert fila.cierre == ganador.json()["cierre"]


async def test_cierre_automatico_y_alumno_a_la_vez(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(uso, timedelta(hours=5))

    _, alumno = await asyncio.gather(
        deps.cerrar_usos_vencidos(),
        client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["ana"]),
    )

    assert alumno.status_code == 409
    fila = await _fila(uso)
    assert fila.cierre == CierreUso.AUTOMATICO
    assert fila.fin == fila.inicio + timedelta(hours=4)


class _AvisosRotos:
    async def uso_cerrado(self, uso: Usage, detalle: str) -> None:
        raise RuntimeError("Firebase caído")


async def test_si_el_aviso_falla_el_uso_se_cierra_igual(client, datos) -> None:
    app.dependency_overrides[deps.get_avisos_usos] = lambda: _AvisosRotos()
    uso = await _uso_activo(client, datos, "ana", "e1")
    viejo = await _uso_activo(client, datos, "beto", "e2")
    await _envejecer(viejo, timedelta(hours=5))

    admin = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["admin"])
    vencidos = await client.get(f"{USOS}/mis-registros", headers=datos.cab["beto"])

    assert admin.status_code == 200, admin.text
    assert (await _fila(uso)).cierre == CierreUso.ADMIN
    assert vencidos.status_code == 200
    assert (await _fila(viejo)).cierre == CierreUso.AUTOMATICO


async def test_no_avisa_a_un_alumno_inactivo(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    async with SessionLocal() as session:
        (await session.get(Usuario, datos.ids["ana"])).activo = False
        await session.commit()

    r = await client.patch(f"{USOS}/{uso}/finalizar", headers=datos.cab["admin"])

    assert r.status_code == 200, r.text
    assert datos.push.avisos == []


async def test_la_revision_periodica_los_cierra(client, datos) -> None:
    uso = await _uso_activo(client, datos, "ana", "e1")
    await _envejecer(uso, timedelta(hours=5))

    cerrados = await deps.cerrar_usos_vencidos()

    assert cerrados >= 1
    assert (await _fila(uso)).cierre == CierreUso.AUTOMATICO


async def test_el_ciclo_sigue_aunque_una_revision_falle(monkeypatch) -> None:
    llamadas = 0
    listo = asyncio.Event()

    async def revisar() -> int:
        nonlocal llamadas
        llamadas += 1
        if llamadas == 1:
            raise RuntimeError("base caída")
        listo.set()
        return 1

    monkeypatch.setattr(main, "cerrar_usos_vencidos", revisar)
    tarea = asyncio.create_task(main._cerrar_usos_periodicamente(0))
    try:
        await asyncio.wait_for(listo.wait(), timeout=5)
    finally:
        tarea.cancel()
    assert llamadas >= 2


def test_horas_texto() -> None:
    assert horas_texto(4) == "4 horas"
    assert horas_texto(1) == "1 hora"
    assert horas_texto(1.5) == "1.5 horas"
    assert horas_texto(0.5) == "0.5 horas"


def test_aviso_sin_equipo_cargado() -> None:
    alumno = User(
        id=3,
        username="a",
        password_hash="x",
        full_name="A",
        rol=Rol.ALUMNO,
        activo=True,
        fcm_token=None,
        created_at=utcnow(),
    )
    uso = Usage(
        id=9,
        alumno_id=3,
        equipo_id=12,
        inicio=utcnow(),
        fin=utcnow(),
        estado=EstadoUso.FINALIZADO,
        cierre=CierreUso.ADMIN,
    )

    aviso = aviso_uso_cerrado(uso, alumno, "detalle")

    assert aviso.titulo == "Administración finalizó tu uso de Equipo 12"
    assert aviso.token == ""


@pytest.mark.parametrize(
    "valores",
    [{"uso_max_horas": 0}, {"uso_max_horas": 24.5}, {"uso_cierre_intervalo": -1}],
)
def test_configuracion_invalida(valores) -> None:
    with pytest.raises(ValidationError):
        Settings(**valores)


def test_configuracion_valida() -> None:
    ajustes = Settings(uso_max_horas=24, uso_cierre_intervalo=0)
    assert ajustes.uso_max_horas == 24 and ajustes.uso_cierre_intervalo == 0


def _alembic(*args: str) -> None:
    r = subprocess.run(
        [sys.executable, "-m", "alembic", *args], capture_output=True, text=True, timeout=120
    )
    assert r.returncode == 0, r.stderr


async def test_la_migracion_cierra_los_que_ya_estaban_olvidados(datos) -> None:
    await engine.dispose()
    _alembic("downgrade", "0010_incidencia_cambio_motivo")
    try:
        async with engine.begin() as conn:
            filas = {}
            for nombre, alumno, equipo, horas, estado in (
                ("viejo", "ana", "e1", 5, "ACTIVO"),
                ("reciente", "beto", "e2", 1, "ACTIVO"),
                ("terminado", "ana", "e2", 30, "FINALIZADO"),
            ):
                filas[nombre] = (
                    await conn.execute(
                        text(
                            'INSERT INTO "Uso" ("alumnoId", "equipoId", "inicio", "fin", '
                            '"estado") VALUES (:alumno, :equipo, '
                            "(now() AT TIME ZONE 'utc') - make_interval(hours => :horas), "
                            "CASE WHEN :estado = 'FINALIZADO' THEN now() AT TIME ZONE 'utc' "
                            'END, CAST(:estado AS "EstadoUso")) RETURNING "id"'
                        ),
                        {
                            "alumno": datos.ids[alumno],
                            "equipo": datos.equipos[equipo],
                            "horas": horas,
                            "estado": estado,
                        },
                    )
                ).scalar_one()
    finally:
        await engine.dispose()
        _alembic("upgrade", "head")

    viejo = await _fila(filas["viejo"])
    reciente = await _fila(filas["reciente"])
    terminado = await _fila(filas["terminado"])
    assert viejo.estado == EstadoUso.FINALIZADO
    assert viejo.cierre == CierreUso.AUTOMATICO
    assert viejo.fin == viejo.inicio + timedelta(hours=4)
    assert viejo.cerrado_por_id is None
    assert reciente.estado == EstadoUso.ACTIVO and reciente.cierre is None
    assert terminado.cierre == CierreUso.ALUMNO
    assert terminado.cerrado_por_id == datos.ids["ana"]
