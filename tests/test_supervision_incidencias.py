"""HU-AD-09: supervisión de incidencias del administrador (filtros, orden, páginas, atraso)."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Usuario
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/incidencias/supervision"
CLAVE = "Password123!"
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia

# nombre: (estado, alumno, técnico, equipo, horas desde el reporte, horas que tardó en resolverse)
# Todas en el laboratorio L salvo "x", en M. "b" y "e2" quedan a un minuto del límite de 24 h.
INCIDENCIAS = {
    "p1": (PENDIENTE, "ana", None, "e1", 80, None),
    "p2": (PENDIENTE, "ana", None, "e2", 2, None),
    "e1": (EN_ATENCION, "ana", "t1", "e1", 30, None),
    "e2": (EN_ATENCION, "jose", "t2", "e2", 24 - 1 / 60, None),
    "r1": (RESUELTA, "jose", "t1", "e1", 100, 3),
    "r2": (RESUELTA, "jose", "t2", "e2", 10, 9),
    "b": (PENDIENTE, "jose", None, "e1", 24 + 1 / 60, None),
    "x": (EN_ATENCION, "jose", "t1", "m1", 5, None),
}


@dataclass
class _Datos:
    marca: str
    lab: str
    lab_m: str
    usuarios: dict[str, int]
    equipos: dict[str, int]
    ids: dict[str, int]
    ahora: datetime
    cabeceras: dict[str, dict[str, str]]


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    lab, lab_m = f"Lab L {marca}", f"Lab M {marca}"
    ahora = utcnow()
    async with SessionLocal() as session:
        usuarios = {
            "admin": Usuario(
                username=f"si-{marca}-admin",
                password_hash=clave,
                full_name="Admin",
                rol=Rol.ADMIN,
                activo=True,
            ),
            "ana": Usuario(
                username=f"si-{marca}-ana",
                password_hash=clave,
                full_name=f"Ána Núñez {marca}",
                matricula=f"M{marca}A",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            "jose": Usuario(
                username=f"si-{marca}-jose",
                password_hash=clave,
                full_name=f"José Pérez {marca}",
                matricula=f"M{marca}J",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            "t1": Usuario(
                username=f"si-{marca}-t1",
                password_hash=clave,
                full_name=f"Beto Soporte {marca}",
                rol=Rol.SOPORTE,
                activo=True,
            ),
            # Dado de baja: sus incidencias siguen contando.
            "t2": Usuario(
                username=f"si-{marca}-t2",
                password_hash=clave,
                full_name=f"Ágata Soporte {marca}",
                rol=Rol.SOPORTE,
                activo=False,
            ),
        }
        equipos = {
            nombre: Equipo(
                codigo=f"SI-{marca}-{nombre.upper()}",
                # El nombre ordena distinto que el código: la tabla ordena por código.
                nombre={"e1": "Zeta", "e2": "Alfa", "m1": "Beta"}[nombre],
                ubicacion="Fila 1",
                laboratorio=lab_m if nombre == "m1" else lab,
                qr_token=f"si-{marca}-{nombre}",
                activo=True,
            )
            for nombre in ("e1", "e2", "m1")
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.flush()
        filas = {}
        for nombre, (estado, alumno, tecnico, equipo, horas, tardo) in INCIDENCIAS.items():
            creada = ahora - timedelta(hours=horas)
            fila = Incidencia(
                equipo_id=equipos[equipo].id,
                reportada_por_id=usuarios[alumno].id,
                atendida_por_id=usuarios[tecnico].id if tecnico else None,
                tipo=TipoIncidencia.RED,
                titulo="Red",
                descripcion=f"Sin red {nombre}",
                estado=estado,
                solucion="Cable cambiado" if estado == RESUELTA else None,
                creada_en=creada,
                actualizada_en=creada,
            )
            session.add(fila)
            await session.flush()
            session.add(
                IncidenciaCambio(
                    incidencia_id=fila.id,
                    estado_nuevo=PENDIENTE,
                    usuario_id=usuarios[alumno].id,
                    creado_en=creada,
                )
            )
            if tardo is not None:
                session.add(
                    IncidenciaCambio(
                        incidencia_id=fila.id,
                        estado_anterior=EN_ATENCION,
                        estado_nuevo=RESUELTA,
                        usuario_id=usuarios[tecnico].id,
                        creado_en=creada + timedelta(hours=tardo),
                    )
                )
            filas[nombre] = fila
        await session.commit()
        ids_usuarios = {k: v.id for k, v in usuarios.items()}
        ids_equipos = {k: v.id for k, v in equipos.items()}
        ids = {k: v.id for k, v in filas.items()}
    cabeceras = {"admin": await _cabeceras(client, f"si-{marca}-admin")}
    for nombre in ("ana", "t1"):
        cabeceras[nombre] = await _cabeceras(client, f"si-{marca}-{nombre}")
    yield _Datos(marca, lab, lab_m, ids_usuarios, ids_equipos, ids, ahora, cabeceras)
    await engine.dispose()
    async with SessionLocal() as session:
        await session.execute(
            delete(Incidencia).where(Incidencia.equipo_id.in_(ids_equipos.values()))
        )
        await session.execute(delete(Equipo).where(Equipo.id.in_(ids_equipos.values())))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids_usuarios.values())))
        await session.commit()


async def _pedir(client, datos: _Datos, **params) -> dict:
    response = await client.get(RUTA, params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 200, response.text
    return response.json()


def _nombres(datos: _Datos, cuerpo: dict) -> list[str]:
    por_id = {v: k for k, v in datos.ids.items()}
    return [por_id[item["id"]] for item in cuerpo["items"]]


async def test_por_defecto_lo_atrasado_primero(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab)
    assert cuerpo["total"] == 7
    assert (cuerpo["pagina"], cuerpo["tamano"]) == (1, 20)
    # Pendientes y en atención de la más antigua; resueltas de la más reciente.
    assert _nombres(datos, cuerpo) == ["p1", "b", "p2", "e1", "e2", "r2", "r1"]


async def test_cada_incidencia_trae_lo_que_muestra_la_tabla(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, orden="folio")
    r1 = next(i for i in cuerpo["items"] if i["id"] == datos.ids["r1"])
    assert r1["folio"].endswith(f"-{datos.ids['r1']:04d}")
    assert r1["estado"] == "RESUELTA"
    assert r1["equipo"]["codigo"] == f"SI-{datos.marca}-E1"
    assert r1["equipo"]["laboratorio"] == datos.lab
    assert r1["reportadaPor"] == {
        "id": datos.usuarios["jose"],
        "username": f"si-{datos.marca}-jose",
        "fullName": f"José Pérez {datos.marca}",
        "matricula": f"M{datos.marca}J",
    }
    assert r1["atendidaPor"]["fullName"] == f"Beto Soporte {datos.marca}"
    assert r1["solucion"] == "Cable cambiado"
    creada = datetime.fromisoformat(r1["creadaEn"].replace("Z", ""))
    resuelta = datetime.fromisoformat(r1["resueltaEn"].replace("Z", ""))
    assert resuelta - creada == timedelta(hours=3)
    p1 = next(i for i in cuerpo["items"] if i["id"] == datos.ids["p1"])
    assert p1["atendidaPor"] is None and p1["resueltaEn"] is None


@pytest.mark.parametrize(
    ("orden", "asc", "desc"),
    [
        (
            "folio",
            ["p1", "p2", "e1", "e2", "r1", "r2", "b"],
            ["b", "r2", "r1", "e2", "e1", "p2", "p1"],
        ),
        # Empates: el reporte más reciente primero.
        (
            "equipo",
            ["b", "e1", "p1", "r1", "p2", "r2", "e2"],
            ["p2", "r2", "e2", "b", "e1", "p1", "r1"],
        ),
        (
            "alumno",
            ["p2", "e1", "p1", "r2", "e2", "b", "r1"],
            ["r2", "e2", "b", "r1", "p2", "e1", "p1"],
        ),
        # Sin acentos ("Ágata" antes que "Beto"); sin técnico al final en ambos sentidos.
        (
            "tecnico",
            ["r2", "e2", "e1", "r1", "p2", "b", "p1"],
            ["e1", "r1", "r2", "e2", "p2", "b", "p1"],
        ),
        (
            "estado",
            ["p2", "b", "p1", "e2", "e1", "r2", "r1"],
            ["r2", "r1", "e2", "e1", "p2", "b", "p1"],
        ),
        (
            "reporte",
            ["r1", "p1", "e1", "b", "e2", "r2", "p2"],
            ["p2", "r2", "e2", "b", "e1", "p1", "r1"],
        ),
        # Abiertas: desde el reporte; resueltas: lo que tardaron (r1 3 h, r2 9 h).
        (
            "antiguedad",
            ["p2", "r1", "r2", "e2", "b", "e1", "p1"],
            ["p1", "e1", "b", "e2", "r2", "r1", "p2"],
        ),
    ],
)
async def test_ordenar_por_columna(client, datos, orden, asc, desc):
    for direccion, esperados in (("asc", asc), ("desc", desc)):
        cuerpo = await _pedir(client, datos, laboratorio=datos.lab, orden=orden, dir=direccion)
        assert _nombres(datos, cuerpo) == esperados, direccion


async def test_ordenar_por_laboratorio(client, datos):
    for direccion, esperados in (("asc", ["e1", "r1", "x"]), ("desc", ["x", "e1", "r1"])):
        cuerpo = await _pedir(
            client,
            datos,
            tecnicoId=datos.usuarios["t1"],
            orden="laboratorio",
            dir=direccion,
        )
        assert _nombres(datos, cuerpo) == esperados, direccion


async def test_filtro_por_estado(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, estado="PENDIENTE")
    assert _nombres(datos, cuerpo) == ["p1", "b", "p2"]


async def test_filtro_por_tecnico_y_sin_asignar(client, datos):
    cuerpo = await _pedir(client, datos, tecnicoId=datos.usuarios["t1"])
    assert _nombres(datos, cuerpo) == ["e1", "x", "r1"]
    # El técnico dado de baja también se consulta.
    cuerpo = await _pedir(client, datos, tecnicoId=datos.usuarios["t2"])
    assert _nombres(datos, cuerpo) == ["e2", "r2"]
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, sinAsignar="true")
    assert _nombres(datos, cuerpo) == ["p1", "b", "p2"]
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, sinAsignar="false")
    assert cuerpo["total"] == 7


async def test_solo_atrasadas_mas_de_24_horas(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, atrasadas="true")
    # "b" lleva 24 h y 1 min; "e2", 23 h 59 min; las resueltas no cuentan.
    assert _nombres(datos, cuerpo) == ["p1", "b", "e1"]
    cuerpo = await _pedir(
        client, datos, laboratorio=datos.lab, atrasadas="true", estado="EN_ATENCION"
    )
    assert _nombres(datos, cuerpo) == ["e1"]


async def test_rango_de_fechas_de_reporte(client, datos):
    def hace(horas: float) -> str:
        return (datos.ahora - timedelta(hours=horas)).isoformat() + "Z"

    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, desde=hace(31), hasta=hace(23))
    assert _nombres(datos, cuerpo) == ["b", "e1", "e2"]
    # `desde` se incluye y `hasta` no.
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, desde=hace(30), hasta=hace(2))
    assert _nombres(datos, cuerpo) == ["b", "e1", "e2", "r2"]


async def test_paginas_sin_repetir_ni_omitir(client, datos):
    vistos = []
    for pagina in (1, 2, 3):
        cuerpo = await _pedir(client, datos, laboratorio=datos.lab, tamano=3, pagina=pagina)
        assert cuerpo["total"] == 7
        assert (cuerpo["pagina"], cuerpo["tamano"]) == (pagina, 3)
        vistos.append(_nombres(datos, cuerpo))
    assert vistos == [["p1", "b", "p2"], ["e1", "e2", "r2"], ["r1"]]
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab, tamano=3, pagina=4)
    assert cuerpo["items"] == [] and cuerpo["total"] == 7


async def test_empates_exactos_se_resuelven_por_id(client, datos):
    creada = datos.ahora - timedelta(hours=50)
    async with SessionLocal() as session:
        extra = [
            Incidencia(
                equipo_id=datos.equipos["m1"],
                reportada_por_id=datos.usuarios["ana"],
                tipo=TipoIncidencia.RED,
                titulo="Red",
                descripcion="Empate",
                estado=PENDIENTE,
                creada_en=creada,
                actualizada_en=creada,
            )
            for _ in range(3)
        ]
        session.add_all(extra)
        await session.commit()
        ids = [i.id for i in extra]
    vistos = []
    for pagina in (1, 2):
        cuerpo = await _pedir(
            client, datos, laboratorio=datos.lab_m, orden="reporte", tamano=2, pagina=pagina
        )
        vistos += [i["id"] for i in cuerpo["items"]]
    # Las tres empatadas (50 h) van antes que "x" (5 h), y entre ellas decide el id.
    assert vistos == [*sorted(ids, reverse=True), datos.ids["x"]]


async def test_sin_resultados(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=f"No existe {datos.marca}")
    assert cuerpo == {"items": [], "total": 0, "pagina": 1, "tamano": 20}
    # El laboratorio debe coincidir completo.
    cuerpo = await _pedir(client, datos, laboratorio=datos.marca)
    assert cuerpo["total"] == 0


async def test_sin_filtros_incluye_todo(client, datos):
    cuerpo = await _pedir(client, datos, tamano=100)
    assert cuerpo["total"] >= 8
    assert len(cuerpo["items"]) == min(cuerpo["total"], 100)


@pytest.mark.parametrize(
    "params",
    [
        {"orden": "prioridad"},
        {"dir": "arriba"},
        {"estado": "CERRADA"},
        {"pagina": 0},
        {"pagina": 100_001},
        {"tamano": 0},
        {"tamano": 101},
        {"tecnicoId": 0},
        {"tecnicoId": 2_147_483_648},
        {"tecnicoId": 1, "sinAsignar": "true"},
        {"atrasadas": "quizas"},
        {"laboratorio": "a\x00b"},
        {"laboratorio": "x" * 201},
        {"desde": "ayer"},
        {"desde": "2026-03-02T00:00:00Z", "hasta": "2026-03-01T00:00:00Z"},
        {"desde": "2026-03-01T00:00:00Z", "hasta": "2026-03-01T00:00:00Z"},
    ],
)
async def test_parametros_invalidos(client, datos, params):
    response = await client.get(RUTA, params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("quien", ["t1", "ana"])
async def test_solo_el_administrador(client, datos, quien):
    response = await client.get(RUTA, headers=datos.cabeceras[quien])
    assert response.status_code == 403


async def test_sin_sesion(client, datos):
    response = await client.get(RUTA)
    assert response.status_code == 401


async def test_coincide_con_lo_que_hacen_alumno_y_soporte(client, datos):
    """Una incidencia reportada, tomada y resuelta desde la app se ve igual aquí."""
    reporte = await client.post(
        "/api/v1/incidencias",
        data={
            "equipoId": str(datos.equipos["m1"]),
            "descripcion": "No enciende",
            "tipo": "HARDWARE",
        },
        headers=datos.cabeceras["ana"],
    )
    assert reporte.status_code in (200, 201), reporte.text
    creada = reporte.json()

    def fila(cuerpo: dict) -> dict:
        (encontrada,) = [i for i in cuerpo["items"] if i["id"] == creada["id"]]
        return encontrada

    vista = fila(await _pedir(client, datos, laboratorio=datos.lab_m, sinAsignar="true"))
    assert vista["folio"] == creada["folio"]
    assert vista["creadaEn"] == creada["creadaEn"]
    assert vista["estado"] == "PENDIENTE" and vista["atendidaPor"] is None

    tomada = await client.patch(
        f"/api/v1/incidencias/{creada['id']}/tomar", headers=datos.cabeceras["t1"]
    )
    assert tomada.status_code == 200, tomada.text
    vista = fila(await _pedir(client, datos, tecnicoId=datos.usuarios["t1"]))
    assert vista["estado"] == "EN_ATENCION"
    assert vista["atendidaPor"]["id"] == datos.usuarios["t1"]

    resuelta = await client.patch(
        f"/api/v1/incidencias/{creada['id']}/solucion",
        json={"solucion": "Fuente reemplazada"},
        headers=datos.cabeceras["t1"],
    )
    assert resuelta.status_code == 200, resuelta.text
    vista = fila(await _pedir(client, datos, laboratorio=datos.lab_m, estado="RESUELTA"))
    detalle = (
        await client.get(f"/api/v1/incidencias/{creada['id']}", headers=datos.cabeceras["admin"])
    ).json()
    for campo in ("folio", "estado", "solucion", "creadaEn", "resueltaEn", "descripcion"):
        assert vista[campo] == detalle[campo], campo
    assert vista["resueltaEn"] == detalle["historial"][-1]["fecha"]
