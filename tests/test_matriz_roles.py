"""HU-GEN-01: cada rol solo entra a lo que le corresponde, y el servidor lo valida.

La matriz de abajo dice qué roles pueden usar cada ruta protegida. Se prueba cada ruta con los
tres roles, sin token y con un token inválido. Si se agrega una ruta a la API sin ponerla aquí,
la prueba de cobertura falla: toda ruta nueva tiene que decidir quién la usa.

Las llamadas no cambian datos: van con ids que no existen y cuerpos vacíos (400 o 404).
"""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, EstadoUso, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine
from app.main import app

CLAVE = "Password123!"
A, S, L = Rol.ADMIN, Rol.SOPORTE, Rol.ALUMNO
TODOS = frozenset({A, S, L})

# (método, ruta) -> roles que la pueden usar. Los demás reciben 403.
MATRIZ: dict[tuple[str, str], frozenset[Rol]] = {
    ("POST", "/api/v1/auth/logout"): TODOS,
    # Equipos: administración (HU-AD-04 a HU-AD-07). Resolver un QR lo hacen el alumno al
    # escanear (HU-AL-02) y el técnico en sitio (HU-ST-09).
    ("GET", "/api/v1/equipos"): frozenset({A}),
    ("POST", "/api/v1/equipos"): frozenset({A}),
    ("GET", "/api/v1/equipos/etiquetas"): frozenset({A}),
    ("GET", "/api/v1/equipos/qr/{qr_token}"): TODOS,
    ("GET", "/api/v1/equipos/{equipment_id}"): frozenset({A}),
    ("PATCH", "/api/v1/equipos/{equipment_id}"): frozenset({A}),
    ("GET", "/api/v1/equipos/{equipment_id}/qr"): frozenset({A}),
    ("POST", "/api/v1/equipos/{equipment_id}/regenerar-qr"): frozenset({A}),
    # Incidencias: el alumno reporta y ve las suyas; soporte las atiende; admin supervisa.
    ("POST", "/api/v1/incidencias"): frozenset({L}),
    ("GET", "/api/v1/incidencias/mis-reportes"): frozenset({L}),
    ("GET", "/api/v1/incidencias"): frozenset({S, A}),
    ("GET", "/api/v1/incidencias/supervision"): frozenset({A}),
    ("GET", "/api/v1/incidencias/supervision/exportar"): frozenset({A}),
    ("GET", "/api/v1/incidencias/qr/{qr_token}"): frozenset({S}),
    ("GET", "/api/v1/incidencias/laboratorios"): frozenset({S, A}),
    ("GET", "/api/v1/incidencias/historial"): frozenset({S, A}),
    # El alumno solo ve las que reportó (ver test_un_alumno_no_ve_la_incidencia_de_otro).
    ("GET", "/api/v1/incidencias/{incident_id}"): TODOS,
    ("GET", "/api/v1/incidencias/{incident_id}/foto"): TODOS,
    ("PATCH", "/api/v1/incidencias/{incident_id}/tomar"): frozenset({S}),
    ("PATCH", "/api/v1/incidencias/{incident_id}/estado"): frozenset({S}),
    ("PATCH", "/api/v1/incidencias/{incident_id}/solucion"): frozenset({S}),
    ("POST", "/api/v1/incidencias/{incident_id}/notas"): frozenset({S}),
    # Avisos al teléfono: cualquier sesión registra o quita el suyo.
    ("POST", "/api/v1/notificaciones/token"): TODOS,
    ("DELETE", "/api/v1/notificaciones/token"): TODOS,
    # Reportes y estadísticas: administración.
    ("GET", "/api/v1/reportes/estadisticas"): frozenset({A}),
    ("GET", "/api/v1/reportes/dashboard"): frozenset({A}),
    ("GET", "/api/v1/reportes/exportar"): frozenset({A}),
    # Usos: el alumno registra y finaliza el suyo; admin consulta y finaliza cualquiera.
    ("POST", "/api/v1/usos"): frozenset({L}),
    ("PATCH", "/api/v1/usos/{usage_id}/finalizar"): frozenset({L, A}),
    ("GET", "/api/v1/usos/mis-registros"): frozenset({L}),
    ("GET", "/api/v1/usos/historial"): frozenset({A}),
    ("GET", "/api/v1/usos/historial/exportar"): frozenset({A}),
    # Personal y alumnos: administración.
    ("GET", "/api/v1/usuarios"): frozenset({A}),
    ("POST", "/api/v1/usuarios"): frozenset({A}),
    ("GET", "/api/v1/usuarios/{user_id}"): frozenset({A}),
    ("PATCH", "/api/v1/usuarios/{user_id}"): frozenset({A}),
}
PUBLICAS = {("GET", "/api/v1/health"), ("POST", "/api/v1/auth/login")}

# Valores que no existen: un rol permitido recibe 404 o 400, nunca cambia nada.
_RELLENO = {
    "qr_token": "no-existe-ningun-qr",
    "equipment_id": "2147483647",
    "incident_id": "2147483647",
    "usage_id": "2147483647",
    "user_id": "2147483647",
}
_SIN_PERMISO = "No tiene permisos para realizar esta acción"


def _url(ruta: str) -> str:
    for nombre, valor in _RELLENO.items():
        ruta = ruta.replace("{" + nombre + "}", valor)
    assert "{" not in ruta, f"falta un valor de relleno para {ruta}"
    return ruta


async def _llamar(client, metodo: str, ruta: str, cabecera: dict[str, str]):
    cuerpo = {"json": {}} if metodo in ("POST", "PATCH") else {}
    return await client.request(metodo, _url(ruta), headers=cabecera, **cuerpo)


@dataclass
class _Cuentas:
    marca: str
    ids: dict[str, int]
    nombres: dict[str, str]


async def _crear(perfiles: dict[str, Rol]) -> _Cuentas:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        filas = {
            nombre: Usuario(
                username=f"mr-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                correo=f"mr-{marca}-{nombre}@uni.mx" if rol == Rol.SOPORTE else None,
                rol=rol,
                activo=True,
            )
            for nombre, rol in perfiles.items()
        }
        session.add_all(filas.values())
        await session.commit()
        return _Cuentas(
            marca, {n: f.id for n, f in filas.items()}, {n: f.username for n, f in filas.items()}
        )


async def _borrar_usuarios(ids) -> None:
    await engine.dispose()
    async with SessionLocal() as session:
        await session.execute(delete(Usuario).where(Usuario.id.in_(list(ids))))
        await session.commit()


async def _entrar(client, cuentas: _Cuentas, nombre: str) -> dict[str, str]:
    r = await client.post(
        "/api/v1/auth/login", json={"username": cuentas.nombres[nombre], "password": CLAVE}
    )
    assert r.status_code == 200, r.text
    return {"Authorization": f"Bearer {r.json()['accessToken']}"}


@pytest.fixture
async def roles(client) -> AsyncIterator[_Cuentas]:
    cuentas = await _crear({A.value: A, S.value: S, L.value: L})
    try:
        yield cuentas
    finally:
        await _borrar_usuarios(cuentas.ids.values())


# --- Cobertura --------------------------------------------------------------------------------


def test_todas_las_rutas_estan_en_la_matriz() -> None:
    en_la_api = {
        (metodo.upper(), ruta)
        for ruta, operaciones in app.openapi()["paths"].items()
        for metodo in operaciones
    }
    sin_clasificar = en_la_api - PUBLICAS - set(MATRIZ)
    assert not sin_clasificar, f"Rutas sin roles en la matriz: {sorted(sin_clasificar)}"
    ya_no_existen = set(MATRIZ) - en_la_api
    assert not ya_no_existen, f"Rutas de la matriz que ya no existen: {sorted(ya_no_existen)}"
    assert all(MATRIZ.values()), "toda ruta protegida debe permitir al menos un rol"


# --- Matriz -----------------------------------------------------------------------------------


@pytest.mark.parametrize(("metodo", "ruta"), sorted(MATRIZ), ids=lambda v: v)
async def test_matriz_de_roles(client, roles: _Cuentas, metodo: str, ruta: str) -> None:
    permitidos = MATRIZ[(metodo, ruta)]
    resultados: dict[str, int] = {}
    for rol in (A, S, L):
        r = await _llamar(client, metodo, ruta, await _entrar(client, roles, rol.value))
        resultados[rol.value] = r.status_code
        if rol in permitidos:
            assert r.status_code not in (401, 403), (rol, r.status_code, r.text)
            assert r.status_code < 500, (rol, r.status_code, r.text)
        else:
            assert r.status_code == 403, (rol, r.status_code, r.text)
            cuerpo = r.json()
            # Mensaje claro y nada más: ningún dato de la ruta (HU-GEN-01).
            assert set(cuerpo) == {"statusCode", "message", "error", "timestamp", "path"}
            assert cuerpo["statusCode"] == 403
            assert cuerpo["error"] == "Forbidden"
            assert cuerpo["message"] == _SIN_PERMISO


@pytest.mark.parametrize(("metodo", "ruta"), sorted(MATRIZ), ids=lambda v: v)
async def test_sin_sesion_valida_responde_401(client, metodo: str, ruta: str) -> None:
    for cabecera in ({}, {"Authorization": "Bearer no-es-un-token"}, {"Authorization": "Basic x"}):
        r = await _llamar(client, metodo, ruta, cabecera)
        assert r.status_code == 401, (cabecera, r.status_code, r.text)
        assert set(r.json()) == {"statusCode", "message", "error", "timestamp", "path"}


async def test_las_rutas_publicas_no_piden_sesion(client) -> None:
    assert (await client.get("/api/v1/health")).status_code == 200
    r = await client.post("/api/v1/auth/login", json={"username": "x", "password": "NoEsLaClave1"})
    assert r.status_code == 401


# --- Datos de otra persona ----------------------------------------------------------------------


@dataclass
class _Ajenos:
    cuentas: _Cuentas
    incidencia: int
    uso: int


@pytest.fixture
async def ajenos(client) -> AsyncIterator[_Ajenos]:
    cuentas = await _crear({"ana": L, "beto": L})
    async with SessionLocal() as session:
        equipo = Equipo(
            codigo=f"MR{cuentas.marca}",
            nombre="Equipo matriz",
            ubicacion="Mesa 1",
            laboratorio="Lab matriz",
            qr_token=f"mr-{cuentas.marca}",
        )
        session.add(equipo)
        await session.flush()
        incidencia = Incidencia(
            equipo_id=equipo.id,
            reportada_por_id=cuentas.ids["ana"],
            tipo=TipoIncidencia.HARDWARE,
            titulo="No enciende",
            descripcion="x",
            estado=EstadoIncidencia.PENDIENTE,
        )
        uso = Uso(
            alumno_id=cuentas.ids["ana"],
            equipo_id=equipo.id,
            inicio=utcnow(),
            estado=EstadoUso.ACTIVO,
        )
        session.add_all([incidencia, uso])
        await session.commit()
        datos = _Ajenos(cuentas, incidencia.id, uso.id)
        equipo_id = equipo.id
    try:
        yield datos
    finally:
        await engine.dispose()
        async with SessionLocal() as session:
            await session.execute(delete(Uso).where(Uso.equipo_id == equipo_id))
            await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
            await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
            await session.commit()
        await _borrar_usuarios(cuentas.ids.values())


async def test_un_alumno_no_ve_la_incidencia_de_otro(client, ajenos: _Ajenos) -> None:
    beto = await _entrar(client, ajenos.cuentas, "beto")
    r = await client.get(f"/api/v1/incidencias/{ajenos.incidencia}", headers=beto)
    assert r.status_code == 403
    assert set(r.json()) == {"statusCode", "message", "error", "timestamp", "path"}
    assert "No enciende" not in r.text

    ana = await _entrar(client, ajenos.cuentas, "ana")
    r = await client.get(f"/api/v1/incidencias/{ajenos.incidencia}", headers=ana)
    assert r.status_code == 200
    assert r.json()["titulo"] == "No enciende"


async def test_un_alumno_no_ve_la_foto_de_otro(client, ajenos: _Ajenos) -> None:
    beto = await _entrar(client, ajenos.cuentas, "beto")
    r = await client.get(f"/api/v1/incidencias/{ajenos.incidencia}/foto", headers=beto)
    assert r.status_code == 403

    # Quien la reportó pasa la revisión (este reporte no tiene foto).
    ana = await _entrar(client, ajenos.cuentas, "ana")
    r = await client.get(f"/api/v1/incidencias/{ajenos.incidencia}/foto", headers=ana)
    assert r.status_code == 404


async def test_un_alumno_no_finaliza_el_uso_de_otro(client, ajenos: _Ajenos) -> None:
    beto = await _entrar(client, ajenos.cuentas, "beto")
    r = await client.patch(f"/api/v1/usos/{ajenos.uso}/finalizar", headers=beto)
    assert r.status_code == 403

    await engine.dispose()
    async with SessionLocal() as session:
        assert (await session.get(Uso, ajenos.uso)).estado == EstadoUso.ACTIVO
