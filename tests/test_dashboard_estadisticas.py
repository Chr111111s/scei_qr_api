"""HU-AD-10: dashboard de estadísticas del administrador por periodo."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, EstadoUso, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/reportes/dashboard"
CLAVE = "Password123!"
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia
H = timedelta(hours=1)

# Equipos: (laboratorio, activo). "e5" tiene un laboratorio en blanco y está dado de baja.
EQUIPOS = {
    "e1": ("A", True),
    "e2": ("A", True),
    "e3": ("B", True),
    "e4": (None, True),
    "e5": ("   ", False),
    "e6": (None, True),
    "e7": ("C", True),
}
# Incidencias del periodo [B, B + 10 d): (equipo, estado, desde B, lo que tardó).
INCIDENCIAS = [
    ("e1", PENDIENTE, 1 * H, None),
    ("e1", EN_ATENCION, 2 * H, None),
    ("e1", RESUELTA, 3 * H, 2 * H),
    ("e1", RESUELTA, 4 * H, 4 * H),
    ("e2", PENDIENTE, timedelta(0), None),  # justo en `desde`: cuenta
    ("e2", PENDIENTE, 5 * H, None),
    ("e2", RESUELTA, 6 * H, 6 * H),
    ("e3", PENDIENTE, 7 * H, None),
    ("e3", PENDIENTE, 8 * H, None),
    ("e3", EN_ATENCION, 8.5 * H, None),
    ("e4", EN_ATENCION, 9 * H, None),
    ("e5", RESUELTA, 10 * H, 12 * H),
    ("e5", PENDIENTE, 11 * H, None),
    ("e6", PENDIENTE, 12 * H, None),
    # Fuera del periodo: un segundo antes y justo en `hasta`.
    ("e1", PENDIENTE, -timedelta(seconds=1), None),
    ("e3", RESUELTA, timedelta(days=10), 100 * H),
]
# Usos: (equipo, desde B, minutos o None si sigue en curso).
USOS = [
    ("e1", 1 * H, 30),
    ("e1", 2 * H, 90),
    ("e2", 3 * H, 60),
    ("e2", timedelta(days=9), None),
    ("e3", 4 * H, 10),
    ("e3", 5 * H, 10),
    ("e3", 6 * H, 10),
    ("e5", 7 * H, 120),
    ("e4", timedelta(0), 40),  # justo en `desde`: cuenta
    ("e4", 8 * H, 20),
    ("e6", 9 * H, 5),
    # Fuera: empieza un minuto antes aunque termine dentro, y justo en `hasta`.
    ("e1", -timedelta(minutes=1), 10),
    ("e6", timedelta(days=10), 10),
]


@dataclass
class _Datos:
    marca: str
    base: datetime
    labs: dict[str, str]
    equipos: dict[str, int]
    usuarios: dict[str, int]
    cabeceras: dict[str, dict[str, str]]

    def periodo(self, inicio: timedelta = timedelta(0), fin=timedelta(days=10)) -> dict:
        return {
            "desde": (self.base + inicio).isoformat() + "Z",
            "hasta": (self.base + fin).isoformat() + "Z",
        }


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


async def _incidencia(session, equipo: int, alumno: int, tecnico: int, caso) -> None:
    _, estado, _, tardo, creada = caso
    fila = Incidencia(
        equipo_id=equipo,
        reportada_por_id=alumno,
        atendida_por_id=None if estado == PENDIENTE else tecnico,
        tipo=TipoIncidencia.RED,
        titulo="Red",
        descripcion="Sin red",
        estado=estado,
        solucion="Cable" if estado == RESUELTA else None,
        creada_en=creada,
        actualizada_en=creada,
    )
    session.add(fila)
    await session.flush()
    session.add(
        IncidenciaCambio(
            incidencia_id=fila.id, estado_nuevo=PENDIENTE, usuario_id=alumno, creado_en=creada
        )
    )
    if tardo is not None:
        session.add(
            IncidenciaCambio(
                incidencia_id=fila.id,
                estado_anterior=EN_ATENCION,
                estado_nuevo=RESUELTA,
                usuario_id=tecnico,
                creado_en=creada + tardo,
            )
        )


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    # Un periodo propio, lejos de los datos de otras pruebas.
    base = datetime(1995, 1, 1) + timedelta(days=(int(marca) // 1000) % 9000)
    # Mayúsculas mezcladas: el orden sin distinguirlas no es el de la base.
    labs = {"A": f"lab b {marca}", "B": f"Lab C {marca}", "C": f"LAB a {marca}"}
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"db-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                matricula=f"D{marca}{nombre}" if rol == Rol.ALUMNO else None,
                rol=rol,
                activo=True,
            )
            for nombre, rol in (
                ("admin", Rol.ADMIN),
                ("ana", Rol.ALUMNO),
                ("jose", Rol.ALUMNO),
                ("t1", Rol.SOPORTE),
            )
        }
        equipos = {
            nombre: Equipo(
                codigo=f"DB-{marca}-{nombre.upper()}",
                # El nombre ordena al revés que el código: el desempate es por código.
                nombre=f"Equipo {9 - int(nombre[1])}",
                ubicacion="Fila 1",
                laboratorio=labs.get(lab, lab) if lab else None,
                qr_token=f"db-{marca}-{nombre}",
                activo=activo,
            )
            for nombre, (lab, activo) in EQUIPOS.items()
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.flush()
        for caso in INCIDENCIAS:
            await _incidencia(
                session,
                equipos[caso[0]].id,
                usuarios["ana"].id,
                usuarios["t1"].id,
                (*caso, base + caso[2]),
            )
        for i, (equipo, desde_base, minutos) in enumerate(USOS):
            inicio = base + desde_base
            session.add(
                Uso(
                    # El único en curso es de "jose": "ana" usa un equipo en otra prueba.
                    alumno_id=usuarios["jose" if minutos is None or i % 2 else "ana"].id,
                    equipo_id=equipos[equipo].id,
                    inicio=inicio,
                    fin=None if minutos is None else inicio + timedelta(minutes=minutos),
                    estado=EstadoUso.ACTIVO if minutos is None else EstadoUso.FINALIZADO,
                )
            )
        await session.commit()
        ids_usuarios = {k: v.id for k, v in usuarios.items()}
        ids_equipos = {k: v.id for k, v in equipos.items()}
    cabeceras = {
        nombre: await _cabeceras(client, f"db-{marca}-{nombre}")
        for nombre in ("admin", "ana", "t1")
    }
    yield _Datos(marca, base, labs, ids_equipos, ids_usuarios, cabeceras)
    await engine.dispose()
    async with SessionLocal() as session:
        equipos_ids = list(ids_equipos.values())
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id.in_(equipos_ids)))
        await session.execute(delete(Uso).where(Uso.equipo_id.in_(equipos_ids)))
        await session.execute(delete(Equipo).where(Equipo.id.in_(equipos_ids)))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids_usuarios.values())))
        await session.commit()


async def _pedir(client, datos: _Datos, **params) -> dict:
    response = await client.get(RUTA, params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 200, response.text
    return response.json()


def _codigos(datos: _Datos, filas: list[dict]) -> list[str]:
    return [f["equipo"]["codigo"].removeprefix(f"DB-{datos.marca}-").lower() for f in filas]


async def test_incidencias_por_estado(client, datos):
    cuerpo = await _pedir(client, datos, **datos.periodo())
    incidencias = cuerpo["incidencias"]
    assert {k: incidencias[k] for k in ("total", "pendientes", "enAtencion", "resueltas")} == {
        "total": 14,
        "pendientes": 7,
        "enAtencion": 3,
        "resueltas": 4,
    }
    assert cuerpo["desde"] == datos.periodo()["desde"].replace(":00Z", ":00.000Z")
    assert cuerpo["hasta"] == datos.periodo()["hasta"].replace(":00Z", ":00.000Z")


async def test_incidencias_por_laboratorio(client, datos):
    cuerpo = await _pedir(client, datos, **datos.periodo())
    # Más incidencias primero; los equipos sin laboratorio o en blanco van juntos.
    assert cuerpo["incidencias"]["porLaboratorio"] == [
        {
            "laboratorio": datos.labs["A"],
            "total": 7,
            "pendientes": 3,
            "enAtencion": 1,
            "resueltas": 3,
        },
        {"laboratorio": None, "total": 4, "pendientes": 2, "enAtencion": 1, "resueltas": 1},
        {
            "laboratorio": datos.labs["B"],
            "total": 3,
            "pendientes": 2,
            "enAtencion": 1,
            "resueltas": 0,
        },
    ]


async def test_tiempo_promedio_de_resolucion(client, datos):
    cuerpo = await _pedir(client, datos, **datos.periodo())
    # (2 + 4 + 6 + 12) / 4 = 6 h; la resuelta en 100 h queda fuera del periodo.
    assert cuerpo["incidencias"]["resolucion"] == {"promedioSegundos": 6 * 3600, "resueltas": 4}
    # Solo las reportadas en el periodo: desde las 3 h quedan 4, 6 y 12 h.
    cuerpo = await _pedir(client, datos, **datos.periodo(inicio=3 * H + timedelta(seconds=1)))
    assert cuerpo["incidencias"]["resolucion"] == {
        "promedioSegundos": round((4 + 6 + 12) / 3 * 3600),
        "resueltas": 3,
    }


async def test_promedio_redondeado_al_segundo(client, datos):
    inicio = datos.base + timedelta(days=30)
    async with SessionLocal() as session:
        for segundos in (10.4, 10.0):
            await _incidencia(
                session,
                datos.equipos["e7"],
                datos.usuarios["ana"],
                datos.usuarios["t1"],
                ("e7", RESUELTA, None, timedelta(seconds=segundos), inicio),
            )
        # Dato inconsistente: abierta, pero con un cambio a resuelta. No cuenta.
        await _incidencia(
            session,
            datos.equipos["e7"],
            datos.usuarios["ana"],
            datos.usuarios["t1"],
            ("e7", PENDIENTE, None, timedelta(hours=5), inicio),
        )
        await session.commit()
    cuerpo = await _pedir(client, datos, **datos.periodo(timedelta(days=30), timedelta(days=31)))
    assert cuerpo["incidencias"]["resolucion"] == {"promedioSegundos": 10, "resueltas": 2}


async def test_equipos_con_mas_incidencias(client, datos):
    cuerpo = await _pedir(client, datos, **datos.periodo())
    filas = cuerpo["incidencias"]["equiposConMas"]
    # Empates por código; solo 5 (e6 empata con e4 y queda fuera).
    assert _codigos(datos, filas) == ["e1", "e2", "e3", "e5", "e4"]
    assert [f["total"] for f in filas] == [4, 3, 3, 2, 1]
    assert filas[0]["equipo"] == {
        "id": datos.equipos["e1"],
        "codigo": f"DB-{datos.marca}-E1",
        "nombre": "Equipo 8",
        "laboratorio": datos.labs["A"],
        "activo": True,
    }
    assert filas[3]["equipo"]["activo"] is False


async def test_usos_del_periodo(client, datos):
    usos = (await _pedir(client, datos, **datos.periodo()))["usos"]
    assert (usos["total"], usos["enCurso"]) == (11, 1)
    # Solo suman los terminados.
    assert usos["segundos"] == 60 * (30 + 90 + 60 + 30 + 120 + 40 + 20 + 5)


async def test_equipos_mas_usados(client, datos):
    filas = (await _pedir(client, datos, **datos.periodo()))["usos"]["equiposMasUsados"]
    assert _codigos(datos, filas) == ["e3", "e1", "e2", "e4", "e5"]
    assert [(f["total"], f["segundos"]) for f in filas] == [
        (3, 1800),
        (2, 7200),
        (2, 3600),  # el uso en curso cuenta, pero no suma tiempo
        (2, 3600),
        (1, 7200),
    ]
    assert filas[4]["equipo"]["activo"] is False


async def test_laboratorios_empatados(client, datos):
    inicio = datos.base + timedelta(days=50)
    async with SessionLocal() as session:
        for equipo in ("e4", "e3", "e7", "e1"):
            await _incidencia(
                session,
                datos.equipos[equipo],
                datos.usuarios["ana"],
                datos.usuarios["t1"],
                (equipo, PENDIENTE, None, None, inicio),
            )
        await session.commit()
    cuerpo = await _pedir(client, datos, **datos.periodo(timedelta(days=50), timedelta(days=51)))
    # Empate: por nombre sin distinguir mayúsculas, y sin laboratorio al final.
    assert [f["laboratorio"] for f in cuerpo["incidencias"]["porLaboratorio"]] == [
        datos.labs["C"],
        datos.labs["A"],
        datos.labs["B"],
        None,
    ]


async def test_periodo_sin_datos(client, datos):
    cuerpo = await _pedir(client, datos, **datos.periodo(timedelta(days=100), timedelta(days=101)))
    assert cuerpo["incidencias"] == {
        "total": 0,
        "pendientes": 0,
        "enAtencion": 0,
        "resueltas": 0,
        "porLaboratorio": [],
        "resolucion": {"promedioSegundos": None, "resueltas": 0},
        "equiposConMas": [],
    }
    assert cuerpo["usos"] == {"total": 0, "enCurso": 0, "segundos": 0, "equiposMasUsados": []}


async def test_solo_desde_o_solo_hasta(client, datos):
    # Sin `hasta` entra también la de `B + 10 d` (y lo demás de la base, más reciente).
    desde = (await _pedir(client, datos, desde=datos.periodo()["desde"]))["incidencias"]
    assert desde["total"] >= 15
    # Sin `desde` entra la de un segundo antes; con `hasta` = B nada del periodo.
    hasta = (await _pedir(client, datos, hasta=datos.periodo()["desde"]))["incidencias"]
    assert datos.labs["A"] in [f["laboratorio"] for f in hasta["porLaboratorio"]]
    fila = next(f for f in hasta["porLaboratorio"] if f["laboratorio"] == datos.labs["A"])
    assert fila["total"] == 1
    cuerpo = await _pedir(client, datos)
    assert cuerpo["desde"] is None and cuerpo["hasta"] is None
    assert cuerpo["incidencias"]["total"] >= 16


async def test_fechas_con_zona_horaria(client, datos):
    # 01:00-05:00 en UTC-05:00 es lo mismo que [B+6 h, B+10 h) en UTC.
    local = datos.base - timedelta(hours=5)
    cuerpo = await _pedir(
        client,
        datos,
        desde=(local + 6 * H).isoformat() + "-05:00",
        hasta=(local + 10 * H).isoformat() + "-05:00",
    )
    assert cuerpo["incidencias"]["total"] == 5  # 6, 7, 8, 8.5 y 9 h
    assert cuerpo["desde"] == (datos.base + 6 * H).isoformat() + ".000Z"


@pytest.mark.parametrize(
    "params",
    [
        {"desde": "ayer"},
        {"hasta": "2026-13-01T00:00:00Z"},
        {"desde": "2026-03-02T00:00:00Z", "hasta": "2026-03-01T00:00:00Z"},
        {"desde": "2026-03-01T00:00:00Z", "hasta": "2026-03-01T00:00:00Z"},
    ],
)
async def test_fechas_invalidas(client, datos, params):
    response = await client.get(RUTA, params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("quien", ["t1", "ana"])
async def test_solo_el_administrador(client, datos, quien):
    response = await client.get(RUTA, headers=datos.cabeceras[quien])
    assert response.status_code == 403


async def test_sin_sesion(client, datos):
    assert (await client.get(RUTA)).status_code == 401


async def test_las_estadisticas_anteriores_siguen_igual(client, datos):
    response = await client.get("/api/v1/reportes/estadisticas", headers=datos.cabeceras["admin"])
    assert response.status_code == 200
    assert set(response.json()) == {
        "equipos",
        "usuarios",
        "usos",
        "incidencias",
        "usosPorEquipo",
        "incidenciasPorTecnico",
    }


async def test_coincide_con_lo_que_hacen_alumno_y_soporte(client, datos):
    """Reportar, tomar, resolver y usar un equipo desde la app se refleja en el dashboard."""
    periodo = {
        "desde": (utcnow() - timedelta(minutes=1)).isoformat() + "Z",
        "hasta": (utcnow() + timedelta(days=1)).isoformat() + "Z",
    }
    lab = datos.labs["C"]

    async def fila_lab() -> dict:
        cuerpo = await _pedir(client, datos, **periodo)
        return next(
            (f for f in cuerpo["incidencias"]["porLaboratorio"] if f["laboratorio"] == lab),
            {"total": 0},
        )

    antes = await _pedir(client, datos, **periodo)
    reporte = await client.post(
        "/api/v1/incidencias",
        data={"equipoId": str(datos.equipos["e7"]), "descripcion": "No enciende", "tipo": "RED"},
        headers=datos.cabeceras["ana"],
    )
    assert reporte.status_code in (200, 201), reporte.text
    incidencia = reporte.json()["id"]
    assert await fila_lab() == {
        "laboratorio": lab,
        "total": 1,
        "pendientes": 1,
        "enAtencion": 0,
        "resueltas": 0,
    }

    tomada = await client.patch(
        f"/api/v1/incidencias/{incidencia}/tomar", headers=datos.cabeceras["t1"]
    )
    assert tomada.status_code == 200, tomada.text
    assert (await fila_lab())["enAtencion"] == 1

    resuelta = await client.patch(
        f"/api/v1/incidencias/{incidencia}/solucion",
        json={"solucion": "Fuente nueva"},
        headers=datos.cabeceras["t1"],
    )
    assert resuelta.status_code == 200, resuelta.text
    assert (await fila_lab())["resueltas"] == 1
    despues = await _pedir(client, datos, **periodo)
    assert (
        despues["incidencias"]["resolucion"]["resueltas"]
        == antes["incidencias"]["resolucion"]["resueltas"] + 1
    )

    uso = await client.post(
        "/api/v1/usos",
        json={"qrToken": f"db-{datos.marca}-e7", "idempotencyKey": f"db-{datos.marca}"},
        headers=datos.cabeceras["ana"],
    )
    assert uso.status_code == 200, uso.text
    en_curso = (await _pedir(client, datos, **periodo))["usos"]
    assert en_curso["total"] == antes["usos"]["total"] + 1
    assert en_curso["enCurso"] == antes["usos"]["enCurso"] + 1
    fin = await client.patch(
        f"/api/v1/usos/{uso.json()['id']}/finalizar", headers=datos.cabeceras["ana"]
    )
    assert fin.status_code == 200, fin.text
    terminado = (await _pedir(client, datos, **periodo))["usos"]
    assert terminado["total"] == antes["usos"]["total"] + 1
    assert terminado["enCurso"] == antes["usos"]["enCurso"]
    assert terminado["segundos"] >= antes["usos"]["segundos"]
