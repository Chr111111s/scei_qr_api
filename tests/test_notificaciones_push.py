"""HU-AL-09 y HU-ST-08: notificaciones push de incidencias."""

import asyncio
import logging
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from time import time_ns
from types import SimpleNamespace

import pytest
from sqlalchemy import delete

from app.api import deps
from app.application.services.avisos_service import aviso_estado, aviso_nueva
from app.application.services.incidencias_service import IncidenciasService
from app.core.config import settings
from app.core.security import hash_password
from app.domain.entities import Equipment, Incident, User
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.domain.ports.push import AvisoPush
from app.infrastructure.db.models import Equipo, Incidencia, Usuario
from app.infrastructure.db.session import SessionLocal, engine
from app.infrastructure.notifications.despacho import DespachoPush
from app.infrastructure.notifications.fcm import CANAL, FcmNotifier
from app.main import app

RUTA = "/api/v1/incidencias"
TOKEN = "/api/v1/notificaciones/token"
CLAVE = "Password123!"


@dataclass
class _Push:
    """Guarda lo que se iba a mandar; puede fallar o reportar tokens vencidos."""

    avisos: list[AvisoPush] = field(default_factory=list)
    vencidos: list[str] = field(default_factory=list)
    error: Exception | None = None

    async def enviar(self, avisos: Sequence[AvisoPush]) -> list[str]:
        if self.error:
            raise self.error
        self.avisos.extend(avisos)
        return [a.token for a in avisos if a.token in self.vencidos]


@dataclass
class _Datos:
    marca: str
    ids: dict[str, int]
    equipo: int
    sin_lab: int
    cabeceras: dict[str, dict[str, str]]
    push: _Push

    def token(self, nombre: str) -> str:
        return f"tok-{self.marca}-{nombre}"

    def avisos(self) -> list[AvisoPush]:
        """Solo los de esta prueba: otras pueden dejar técnicos con token."""
        return [a for a in self.push.avisos if (a.token or "").startswith(f"tok-{self.marca}-")]

    def para(self, nombre: str) -> list[AvisoPush]:
        return [a for a in self.push.avisos if a.token == self.token(nombre)]


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


async def _token_de(user_id: int) -> str | None:
    async with SessionLocal() as session:
        fila = await session.get(Usuario, user_id)
        assert fila is not None
        return fila.fcm_token


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    # nombre: (rol, activo, con token)
    perfiles = {
        "ana": (Rol.ALUMNO, True, True),
        "beto": (Rol.ALUMNO, True, True),
        "ciro": (Rol.ALUMNO, True, False),
        "t1": (Rol.SOPORTE, True, True),
        "t2": (Rol.SOPORTE, True, True),
        "t3": (Rol.SOPORTE, True, False),
        "baja": (Rol.SOPORTE, False, True),
        "admin": (Rol.ADMIN, True, True),
    }
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"push-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre.capitalize()}",
                rol=rol,
                activo=activo,
                fcm_token=f"tok-{marca}-{nombre}" if con_token else None,
            )
            for nombre, (rol, activo, con_token) in perfiles.items()
        }
        equipo = Equipo(
            codigo=f"PU-{marca}",
            nombre="Equipo",
            ubicacion="Fila A",
            laboratorio=f"Lab {marca}",
            qr_token=f"pu-{marca}",
        )
        sin_lab = Equipo(
            codigo=f"PS-{marca}",
            nombre="Equipo",
            ubicacion="Bodega",
            laboratorio="  ",
            qr_token=f"ps-{marca}",
        )
        session.add_all([*usuarios.values(), equipo, sin_lab])
        await session.commit()
        ids = {nombre: u.id for nombre, u in usuarios.items()}
        equipos = (equipo.id, sin_lab.id)
    cabeceras = {
        nombre: await _cabeceras(client, f"push-{marca}-{nombre}")
        for nombre in ("ana", "beto", "ciro", "t1", "t2", "admin")
    }
    push = _Push()
    app.dependency_overrides[deps.get_despacho] = lambda: DespachoPush(
        push, deps._limpiar_tokens, en_segundo_plano=False
    )
    try:
        yield _Datos(marca, ids, *equipos, cabeceras, push)
    finally:
        app.dependency_overrides.pop(deps.get_despacho, None)
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Incidencia).where(Incidencia.equipo_id.in_(equipos)))
            await session.execute(delete(Equipo).where(Equipo.id.in_(equipos)))
            await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
            await session.commit()


async def _reportar(client, datos: _Datos, alumno="ana", equipo=None, **extra) -> dict:
    response = await client.post(
        RUTA,
        headers=datos.cabeceras[alumno],
        data={
            "equipoId": str(equipo or datos.equipo),
            "tipo": "PERIFERICOS",
            "titulo": "Mouse roto",
            "descripcion": "No responde",
            **extra,
        },
    )
    assert response.status_code == 200, response.text
    return response.json()


async def _patch(client, datos: _Datos, id_: int, accion: str, quien="t1", **cuerpo):
    return await client.patch(
        f"{RUTA}/{id_}/{accion}", headers=datos.cabeceras[quien], json=cuerpo or None
    )


# --- HU-ST-08: incidencia nueva -----------------------------------------------------


async def test_nueva_incidencia_avisa_a_los_tecnicos_activos(client, datos):
    creada = await _reportar(client, datos)
    folio, id_ = creada["folio"], creada["id"]
    # Solo técnicos activos con teléfono; ni alumnos, ni admin, ni dados de baja.
    assert all(isinstance(a.token, str) and a.token for a in datos.push.avisos)
    assert sorted(a.token for a in datos.avisos()) == [datos.token("t1"), datos.token("t2")]
    aviso = datos.para("t1")[0]
    assert aviso.titulo == f"Nueva incidencia {folio}"
    assert aviso.cuerpo == f"PU-{datos.marca} · Lab {datos.marca} — Periféricos: Mouse roto"
    assert aviso.datos == {
        "tipo": "incidencia",
        "incidenciaId": str(id_),
        "usuarioId": str(datos.ids["t1"]),
    }
    assert datos.para("t2")[0].datos["usuarioId"] == str(datos.ids["t2"])


async def test_reintento_del_reporte_no_vuelve_a_avisar(client, datos):
    await _reportar(client, datos, idempotencyKey="clave-1")
    await _reportar(client, datos, idempotencyKey="clave-1")
    assert len(datos.para("t1")) == 1


async def test_equipo_sin_laboratorio(client, datos):
    await _reportar(client, datos, equipo=datos.sin_lab)
    assert datos.para("t1")[0].cuerpo == f"PS-{datos.marca} — Periféricos: Mouse roto"


# --- HU-AL-09: cambios de estado ----------------------------------------------------


async def test_tomarla_avisa_solo_al_alumno_que_reporto(client, datos):
    creada = await _reportar(client, datos)
    datos.push.avisos.clear()
    assert (await _patch(client, datos, creada["id"], "tomar")).status_code == 200
    assert [a.token for a in datos.avisos()] == [datos.token("ana")]
    aviso = datos.para("ana")[0]
    assert aviso.titulo == f"Tu reporte {creada['folio']} está en atención"
    assert aviso.cuerpo == f"PU-{datos.marca} · Lab {datos.marca} — Lo atiende Persona T1"
    assert aviso.datos == {
        "tipo": "reporte",
        "incidenciaId": str(creada["id"]),
        "usuarioId": str(datos.ids["ana"]),
    }
    # Repetirla no vuelve a avisar.
    assert (await _patch(client, datos, creada["id"], "tomar")).status_code == 200
    assert len(datos.para("ana")) == 1


async def test_cambiar_estado_a_en_atencion_avisa(client, datos):
    creada = await _reportar(client, datos, alumno="beto")
    datos.push.avisos.clear()
    response = await _patch(client, datos, creada["id"], "estado", estado="EN_ATENCION")
    assert response.status_code == 200
    assert [a.titulo for a in datos.avisos()] == [f"Tu reporte {creada['folio']} está en atención"]
    assert datos.avisos()[0].token == datos.token("beto")


async def test_resolverla_avisa_con_el_inicio_de_la_solucion(client, datos):
    creada = await _reportar(client, datos)
    await _patch(client, datos, creada["id"], "tomar")
    datos.push.avisos.clear()
    solucion = "Se cambió el cable   del mouse.\n" + "x" * 150
    response = await _patch(client, datos, creada["id"], "solucion", solucion=solucion)
    assert response.status_code == 200
    aviso = datos.para("ana")[0]
    assert aviso.titulo == f"Tu reporte {creada['folio']} fue resuelto"
    resumen = aviso.cuerpo.split(" — ", 1)[1]
    assert len(resumen) == 100 and resumen.endswith("…")
    assert resumen.startswith("Se cambió el cable del mouse. xxx")
    # Repetir la misma solución no vuelve a avisar.
    await _patch(client, datos, creada["id"], "solucion", solucion=solucion)
    assert len(datos.para("ana")) == 1
    assert [a.token for a in datos.avisos()] == [datos.token("ana")]


async def test_solucion_que_otro_ya_guardo_no_vuelve_a_avisar(client, datos, monkeypatch):
    """Carrera: la primera lectura aún no ve la solución que otra petición acaba de
    guardar; la actualización ya no cambia nada y no debe avisar otra vez."""
    creada = await _reportar(client, datos)
    await _patch(client, datos, creada["id"], "tomar")
    assert (
        await _patch(client, datos, creada["id"], "solucion", solucion="Listo")
    ).status_code == 200
    datos.push.avisos.clear()
    original = IncidenciasService._ya_resuelta
    llamadas = []

    def lectura_vieja(incidencia, tecnico_id, texto):
        llamadas.append(1)
        return False if len(llamadas) == 1 else original(incidencia, tecnico_id, texto)

    monkeypatch.setattr(IncidenciasService, "_ya_resuelta", staticmethod(lectura_vieja))
    validar = IncidenciasService._validar_resolucion
    validaciones = []

    def validar_vieja(incidencia, tecnico_id):
        validaciones.append(1)
        if len(validaciones) > 1:
            validar(incidencia, tecnico_id)

    monkeypatch.setattr(IncidenciasService, "_validar_resolucion", staticmethod(validar_vieja))
    response = await _patch(client, datos, creada["id"], "solucion", solucion="Listo")
    assert response.status_code == 200
    assert len(llamadas) == 2
    assert datos.avisos() == []


async def test_alumno_sin_telefono_no_recibe_nada(client, datos):
    creada = await _reportar(client, datos, alumno="ciro")
    datos.push.avisos.clear()
    await _patch(client, datos, creada["id"], "tomar")
    await _patch(client, datos, creada["id"], "solucion", solucion="Listo")
    assert datos.avisos() == []
    assert all(isinstance(a.token, str) and a.token for a in datos.push.avisos)


async def test_alumno_dado_de_baja_no_recibe_nada(client, datos):
    creada = await _reportar(client, datos)
    async with SessionLocal() as session:
        fila = await session.get(Usuario, datos.ids["ana"])
        assert fila is not None
        fila.activo = False
        await session.commit()
    datos.push.avisos.clear()
    assert (await _patch(client, datos, creada["id"], "tomar")).status_code == 200
    assert datos.avisos() == []


async def test_un_error_al_preparar_el_aviso_no_rompe_el_cambio(client, datos, caplog):
    class _Falla:
        async def incidencia_nueva(self, incidencia):
            raise RuntimeError("sin base")

        async def estado_cambiado(self, incidencia):
            raise RuntimeError("sin base")

    app.dependency_overrides[deps.get_avisos] = _Falla
    try:
        with caplog.at_level(logging.ERROR):
            creada = await _reportar(client, datos)
            response = await _patch(client, datos, creada["id"], "tomar")
    finally:
        app.dependency_overrides.pop(deps.get_avisos, None)
    assert response.status_code == 200
    assert "No se pudo preparar el aviso" in caplog.text


async def test_un_error_al_enviar_no_rompe_el_cambio(client, datos, caplog):
    datos.push.error = RuntimeError("Firebase caído")
    with caplog.at_level(logging.ERROR):
        creada = await _reportar(client, datos)
        response = await _patch(client, datos, creada["id"], "tomar")
    assert response.status_code == 200
    assert response.json()["estado"] == "EN_ATENCION"
    assert "Error enviando notificaciones push" in caplog.text


async def test_tokens_vencidos_se_borran(client, datos):
    datos.push.vencidos = [datos.token("t2")]
    await _reportar(client, datos)
    assert await _token_de(datos.ids["t2"]) is None
    assert await _token_de(datos.ids["t1"]) == datos.token("t1")


# --- Registro del token ------------------------------------------------------------


async def test_mismo_telefono_con_otra_cuenta(client, datos):
    compartido = f"tel-{datos.marca}"
    for alumno in ("ana", "beto"):
        response = await client.post(
            TOKEN, headers=datos.cabeceras[alumno], json={"token": f"  {compartido} "}
        )
        assert response.status_code == 201
        assert response.json() == {"registered": True}
    # El teléfono ahora es de Beto: Ana deja de recibir sus avisos ahí.
    assert await _token_de(datos.ids["ana"]) is None
    assert await _token_de(datos.ids["beto"]) == compartido


async def test_quitar_el_token(client, datos):
    response = await client.delete(TOKEN, headers=datos.cabeceras["ana"])
    assert response.status_code == 204 and response.content == b""
    assert await _token_de(datos.ids["ana"]) is None
    assert await _token_de(datos.ids["beto"]) == datos.token("beto")


async def test_cerrar_sesion_quita_el_token(client, datos):
    response = await client.post("/api/v1/auth/logout", headers=datos.cabeceras["t1"])
    assert response.status_code == 200
    assert await _token_de(datos.ids["t1"]) is None
    await _reportar(client, datos)
    assert [a.token for a in datos.avisos()] == [datos.token("t2")]


@pytest.mark.parametrize("token", ["", "   ", "a b", "a\x00b", "x" * 4097])
async def test_token_invalido(client, datos, token):
    response = await client.post(TOKEN, headers=datos.cabeceras["ana"], json={"token": token})
    assert response.status_code in (400, 422), response.text
    assert await _token_de(datos.ids["ana"]) == datos.token("ana")


async def test_token_sin_sesion(client):
    assert (await client.post(TOKEN, json={"token": "x"})).status_code == 401
    assert (await client.delete(TOKEN)).status_code == 401


# --- Unidades ----------------------------------------------------------------------


def _incidencia(**cambios) -> Incident:
    base = {
        "id": 7,
        "equipo_id": 3,
        "reportada_por_id": 9,
        "atendida_por_id": None,
        "titulo": "No enciende",
        "descripcion": "x",
        "foto_url": None,
        "estado": EstadoIncidencia.PENDIENTE,
        "solucion": None,
        "creada_en": datetime(2026, 3, 1),
        "actualizada_en": datetime(2026, 3, 1),
        "tipo": TipoIncidencia.HARDWARE,
    }
    return Incident(**(base | cambios))


def _usuario(**cambios) -> User:
    base = {
        "id": 9,
        "username": "u",
        "password_hash": "h",
        "full_name": "Ana",
        "rol": Rol.ALUMNO,
        "activo": True,
        "fcm_token": "tk",
        "created_at": datetime(2026, 1, 1),
    }
    return User(**(base | cambios))


def test_textos_sin_equipo_cargado_ni_tecnico():
    nueva = aviso_nueva(_incidencia(), _usuario(id=2, rol=Rol.SOPORTE))
    assert nueva.cuerpo == "Equipo 3 — Hardware: No enciende"
    assert nueva.titulo == "Nueva incidencia INC-2026-0007"
    en_atencion = aviso_estado(_incidencia(estado=EstadoIncidencia.EN_ATENCION), _usuario())
    assert en_atencion is not None and en_atencion.cuerpo == "Equipo 3"
    resuelta = aviso_estado(_incidencia(estado=EstadoIncidencia.RESUELTA), _usuario())
    assert resuelta is not None and resuelta.cuerpo == "Equipo 3"
    assert aviso_estado(_incidencia(), _usuario()) is None
    equipo = Equipment(
        id=3,
        codigo="LAB-1",
        nombre="PC",
        ubicacion="F",
        descripcion=None,
        laboratorio=None,
        qr_token="q",
        activo=True,
        created_at=datetime(2026, 1, 1),
    )
    assert aviso_nueva(_incidencia(equipo=equipo), _usuario()).cuerpo.startswith("LAB-1 — ")


class _Vencido(Exception):
    pass


class _OtroError(Exception):
    pass


def _messaging(resultados):
    enviados: list = []

    def send_each(mensajes):
        enviados.extend(mensajes)
        return SimpleNamespace(responses=resultados)

    return enviados, SimpleNamespace(
        Message=lambda **kw: kw,
        Notification=lambda **kw: kw,
        AndroidConfig=lambda **kw: kw,
        AndroidNotification=lambda **kw: kw,
        UnregisteredError=_Vencido,
        SenderIdMismatchError=_Vencido,
        send_each=send_each,
    )


async def test_fcm_arma_los_mensajes_y_detecta_tokens_vencidos():
    enviados, messaging = _messaging(
        [
            SimpleNamespace(success=True, exception=None),
            SimpleNamespace(success=False, exception=_Vencido()),
            SimpleNamespace(success=False, exception=_OtroError()),
        ]
    )
    fcm = FcmNotifier(settings, messaging)
    avisos = [AvisoPush(f"t{i}", "Título", "Cuerpo", {"tipo": "reporte"}) for i in range(3)]
    assert await fcm.enviar(avisos) == ["t1"]
    assert enviados[0] == {
        "token": "t0",
        "notification": {"title": "Título", "body": "Cuerpo"},
        "data": {"tipo": "reporte"},
        "android": {"priority": "high", "notification": {"channel_id": CANAL}},
    }
    assert await fcm.enviar([]) == []


async def test_fcm_sin_credenciales_no_envia(monkeypatch):
    monkeypatch.setattr(settings, "firebase_service_account", None)
    fcm = FcmNotifier(settings)
    fcm.initialize()
    assert not fcm.enabled
    assert await fcm.enviar([AvisoPush("t", "a", "b", {})]) == []


async def test_despacho_en_segundo_plano():
    push = _Push()
    limpiados: list[str] = []

    async def limpiar(tokens):
        limpiados.extend(tokens)

    push.vencidos = ["b"]
    despacho = DespachoPush(push, limpiar)
    await despacho([AvisoPush("a", "", "", {}), AvisoPush("b", "", "", {})])
    # No espera el envío: termina después.
    assert push.avisos == []
    await asyncio.sleep(0.05)
    assert [a.token for a in push.avisos] == ["a", "b"]
    assert limpiados == ["b"]
    assert not despacho._pendientes
