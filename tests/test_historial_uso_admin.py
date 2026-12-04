"""HU-AD-08: registros de uso para el administrador (filtros, orden, páginas, consistencia)."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.config import settings
from app.core.security import hash_password
from app.domain.enums import EstadoUso, Rol
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/usos/historial"
CLAVE = "Password123!"
# Todas las horas son UTC sin zona, como las guarda la base.
BASE = datetime(2026, 3, 10, 12, 0, 0)


@pytest.fixture(autouse=True)
def _sin_cierre_automatico(monkeypatch):
    """Los usos son de fechas fijas y uno sigue en curso: aquí no se prueba HU-AL-04."""
    monkeypatch.setattr(settings, "uso_max_horas", 1_000_000)


@dataclass
class _Datos:
    marca: str
    lab_a: str
    lab_b: str
    equipos: dict[str, int]
    alumnos: dict[str, int]
    usos: dict[str, int]
    qr: dict[str, str]
    cabeceras: dict[str, dict[str, str]]


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


# nombre: (alumno, equipo, minutos desde BASE, duración en minutos o None si sigue en curso)
USOS = {
    "u1": ("ana", "a1", 0, 30),
    "u2": ("jose", "a1", 60, 90),
    "u3": ("ana", "a2", 24 * 60, 10),
    "u4": ("jose", "b1", 24 * 60 + 5, 45),
    "u5": ("lu", "a2", 2 * 24 * 60, None),
    "u6": ("lu", "b1", -24 * 60, 120),
}


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            "admin": Usuario(
                username=f"hu-{marca}-admin",
                password_hash=clave,
                full_name="Admin",
                rol=Rol.ADMIN,
                activo=True,
            ),
            "soporte": Usuario(
                username=f"hu-{marca}-sop",
                password_hash=clave,
                full_name="Soporte",
                rol=Rol.SOPORTE,
                activo=True,
            ),
            "ana": Usuario(
                username=f"hu-{marca}-ana",
                password_hash=clave,
                full_name=f"Ána Núñez {marca}",
                matricula=f"M{marca}A",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            "jose": Usuario(
                username=f"hu-{marca}-jose",
                password_hash=clave,
                full_name=f"José Pérez {marca}",
                matricula=f"M{marca}J",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            "lu": Usuario(
                username=f"hu-{marca}-lu_100%",
                password_hash=clave,
                full_name=f"Lu Zeta {marca}",
                matricula=None,
                rol=Rol.ALUMNO,
                activo=True,
            ),
        }
        lab_a, lab_b = f"Lab A {marca}", f"Lab B {marca}"
        equipos = {
            "a1": Equipo(
                codigo=f"HU-{marca}-A1",
                nombre="Alfa uno",
                ubicacion="Fila 1",
                laboratorio=lab_a,
                qr_token=f"hu-{marca}-qa1",
                activo=True,
            ),
            # Dado de baja: su historial se conserva.
            "a2": Equipo(
                codigo=f"HU-{marca}-A2",
                nombre="Alfa dos",
                ubicacion="Fila 2",
                laboratorio=lab_a,
                qr_token=f"hu-{marca}-qa2",
                activo=False,
            ),
            "b1": Equipo(
                codigo=f"HU-{marca}-B1",
                nombre="Beta uno",
                ubicacion="Fila 1",
                laboratorio=lab_b,
                qr_token=f"hu-{marca}-qb1",
                activo=True,
            ),
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.flush()
        usos = {}
        for nombre, (alumno, equipo, minutos, duracion) in USOS.items():
            inicio = BASE + timedelta(minutes=minutos)
            usos[nombre] = Uso(
                alumno_id=usuarios[alumno].id,
                equipo_id=equipos[equipo].id,
                inicio=inicio,
                fin=None if duracion is None else inicio + timedelta(minutes=duracion),
                estado=EstadoUso.ACTIVO if duracion is None else EstadoUso.FINALIZADO,
            )
        session.add_all(usos.values())
        await session.commit()
        ids_usuarios = {k: v.id for k, v in usuarios.items()}
        ids_equipos = {k: v.id for k, v in equipos.items()}
        ids_usos = {k: v.id for k, v in usos.items()}
        qr = {k: v.qr_token for k, v in equipos.items()}
    cabeceras = {
        k: await _cabeceras(client, f"hu-{marca}-{s}")
        for k, s in (("admin", "admin"), ("soporte", "sop"), ("ana", "ana"))
    }
    yield _Datos(marca, lab_a, lab_b, ids_equipos, ids_usuarios, ids_usos, qr, cabeceras)
    await engine.dispose()
    async with SessionLocal() as session:
        await session.execute(delete(Uso).where(Uso.equipo_id.in_(ids_equipos.values())))
        await session.execute(delete(Equipo).where(Equipo.id.in_(ids_equipos.values())))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids_usuarios.values())))
        await session.commit()


async def _pedir(client, datos: _Datos, **params) -> dict:
    response = await client.get(RUTA, params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 200, response.text
    return response.json()


def _nombres(datos: _Datos, cuerpo: dict) -> list[str]:
    por_id = {v: k for k, v in datos.usos.items()}
    return [por_id[item["id"]] for item in cuerpo["items"]]


async def test_mis_usos_con_todos_sus_datos(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab_a)
    assert cuerpo["total"] == 4
    assert cuerpo["pagina"] == 1 and cuerpo["tamano"] == 20
    # Por defecto: el inicio más reciente primero.
    assert _nombres(datos, cuerpo) == ["u5", "u3", "u2", "u1"]
    u2 = cuerpo["items"][2]
    assert u2["inicio"] == "2026-03-10T13:00:00.000Z"
    assert u2["fin"] == "2026-03-10T14:30:00.000Z"
    assert u2["estado"] == "FINALIZADO"
    assert u2["equipo"]["codigo"] == f"HU-{datos.marca}-A1"
    assert u2["equipo"]["laboratorio"] == datos.lab_a
    assert u2["alumno"] == {
        "id": datos.alumnos["jose"],
        "username": f"hu-{datos.marca}-jose",
        "fullName": f"José Pérez {datos.marca}",
        "matricula": f"M{datos.marca}J",
    }
    en_curso = cuerpo["items"][0]
    assert en_curso["fin"] is None and en_curso["estado"] == "ACTIVO"
    assert en_curso["equipo"]["activo"] is False


async def test_filtros_por_equipo_y_alumno_id(client, datos):
    cuerpo = await _pedir(client, datos, equipoId=datos.equipos["b1"])
    assert sorted(_nombres(datos, cuerpo)) == ["u4", "u6"]
    cuerpo = await _pedir(
        client, datos, equipoId=datos.equipos["b1"], alumnoId=datos.alumnos["jose"]
    )
    assert _nombres(datos, cuerpo) == ["u4"]


# "{m}" es la marca de la prueba: acota la búsqueda a sus alumnos.
@pytest.mark.parametrize(
    ("texto", "esperados"),
    [
        ("ana nunez {m}", ["u3", "u1"]),  # nombre sin acentos
        ("ÁNA NÚÑEZ {m}", ["u3", "u1"]),  # mayúsculas y acentos
        ("josé pérez {m}", ["u4", "u2"]),
        ("{m}-jose", ["u4", "u2"]),  # usuario
        ("M{m}J", ["u4", "u2"]),  # matrícula
        ("{m}-lu_100%", ["u5", "u6"]),  # comodines escritos tal cual
        ("{m}-j_se", []),  # "_" no es comodín
        ("{m}-%", []),  # "%" no es comodín
    ],
)
async def test_busqueda_de_alumno(client, datos, texto, esperados):
    cuerpo = await _pedir(client, datos, alumno=f"  {texto.format(m=datos.marca)} ")
    assert _nombres(datos, cuerpo) == esperados


async def test_rango_de_fechas_desde_incluido_hasta_excluido(client, datos):
    dia2 = BASE.replace(hour=0) + timedelta(days=1)
    for lab, esperados in ((datos.lab_a, ["u3"]), (datos.lab_b, ["u4"])):
        cuerpo = await _pedir(
            client,
            datos,
            laboratorio=lab,
            desde=(BASE + timedelta(days=1)).isoformat() + "Z",
            hasta=(dia2 + timedelta(days=1)).isoformat() + "Z",
        )
        assert _nombres(datos, cuerpo) == esperados
    # Exactamente en el límite.
    inicio_u3 = (BASE + timedelta(days=1)).isoformat()
    assert (
        _nombres(
            datos,
            await _pedir(
                client, datos, laboratorio=datos.lab_a, desde=inicio_u3 + "Z", hasta=inicio_u3 + "Z"
            ),
        )
        == []
    )
    assert "u3" in _nombres(
        datos, await _pedir(client, datos, laboratorio=datos.lab_a, desde=inicio_u3 + "Z")
    )
    assert "u3" not in _nombres(
        datos, await _pedir(client, datos, laboratorio=datos.lab_a, hasta=inicio_u3 + "Z")
    )
    # Con zona: 06:00 en UTC-6 son las 12:00 UTC.
    cuerpo = await _pedir(
        client,
        datos,
        laboratorio=datos.lab_a,
        desde="2026-03-10T06:00:00-06:00",
        hasta="2026-03-10T06:00:01-06:00",
    )
    assert _nombres(datos, cuerpo) == ["u1"]


@pytest.mark.parametrize(
    ("orden", "direccion", "esperados"),
    [
        ("inicio", "desc", ["u5", "u4", "u3", "u2", "u1", "u6"]),
        ("inicio", "asc", ["u6", "u1", "u2", "u3", "u4", "u5"]),
        # El uso en curso va al final en los dos sentidos.
        ("fin", "asc", ["u6", "u1", "u2", "u3", "u4", "u5"]),
        ("fin", "desc", ["u4", "u3", "u2", "u1", "u6", "u5"]),
        ("duracion", "asc", ["u3", "u1", "u4", "u2", "u6", "u5"]),
        ("duracion", "desc", ["u6", "u2", "u4", "u1", "u3", "u5"]),
        # Empates: el inicio más reciente primero.
        ("equipo", "asc", ["u2", "u1", "u5", "u3", "u4", "u6"]),
        ("equipo", "desc", ["u4", "u6", "u5", "u3", "u2", "u1"]),
        ("laboratorio", "asc", ["u5", "u3", "u2", "u1", "u4", "u6"]),
        ("laboratorio", "desc", ["u4", "u6", "u5", "u3", "u2", "u1"]),
        ("alumno", "asc", ["u3", "u1", "u4", "u2", "u5", "u6"]),
        ("alumno", "desc", ["u5", "u6", "u4", "u2", "u3", "u1"]),
    ],
)
async def test_ordenar_por_columna(client, datos, orden, direccion, esperados):
    cuerpo = await _pedir(client, datos, alumno=datos.marca, orden=orden, dir=direccion)
    assert _nombres(datos, cuerpo) == esperados


async def test_empates_exactos_se_resuelven_por_id(client, datos):
    async with SessionLocal() as session:
        extra = [
            Uso(
                alumno_id=datos.alumnos["ana"],
                equipo_id=datos.equipos["b1"],
                inicio=BASE + timedelta(days=5),
                fin=BASE + timedelta(days=5, minutes=1),
                estado=EstadoUso.FINALIZADO,
            )
            for _ in range(3)
        ]
        session.add_all(extra)
        await session.commit()
        ids = [u.id for u in extra]
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab_b, tamano=2)
    vistos = [i["id"] for i in cuerpo["items"]]
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab_b, tamano=2, pagina=2)
    vistos += [i["id"] for i in cuerpo["items"]]
    cuerpo = await _pedir(client, datos, laboratorio=datos.lab_b, tamano=2, pagina=3)
    vistos += [i["id"] for i in cuerpo["items"]]
    assert vistos == [*sorted(ids, reverse=True), datos.usos["u4"], datos.usos["u6"]]


async def test_paginas_sin_repetir_ni_omitir(client, datos):
    vistos = []
    for pagina in (1, 2, 3):
        cuerpo = await _pedir(client, datos, alumno=datos.marca, tamano=4, pagina=pagina)
        assert cuerpo["total"] == 6
        assert cuerpo["pagina"] == pagina and cuerpo["tamano"] == 4
        vistos += _nombres(datos, cuerpo)
    assert vistos == ["u5", "u4", "u3", "u2", "u1", "u6"]
    # La tercera página ya no existe: vacía, con el total.
    cuerpo = await _pedir(client, datos, alumno=datos.marca, tamano=4, pagina=3)
    assert cuerpo["items"] == [] and cuerpo["total"] == 6


async def test_sin_resultados(client, datos):
    cuerpo = await _pedir(client, datos, laboratorio=f"No existe {datos.marca}")
    assert cuerpo == {"items": [], "total": 0, "pagina": 1, "tamano": 20}
    # El laboratorio debe coincidir completo: una parte del nombre no basta.
    cuerpo = await _pedir(client, datos, laboratorio=datos.marca)
    assert cuerpo["total"] == 0


async def test_sin_filtros_incluye_todo(client, datos):
    cuerpo = await _pedir(client, datos, tamano=100)
    assert cuerpo["total"] >= 6
    assert len(cuerpo["items"]) == min(cuerpo["total"], 100)


@pytest.mark.parametrize(
    "params",
    [
        {"orden": "alumnoId"},
        {"dir": "arriba"},
        {"pagina": 0},
        {"pagina": 100_001},
        {"tamano": 0},
        {"tamano": 101},
        {"equipoId": 0},
        {"equipoId": 2_147_483_648},
        {"alumnoId": "x"},
        {"alumno": "x" * 101},
        {"alumno": "a\x00b"},
        {"laboratorio": "a\x00b"},
        {"desde": "ayer"},
        {"desde": "0001-01-01T00:00:00+14:00"},
    ],
)
async def test_parametros_invalidos(client, datos, params):
    response = await client.get(RUTA, params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 400, response.text


async def test_busqueda_de_espacios_es_sin_filtro(client, datos):
    cuerpo = await _pedir(client, datos, alumno="   ", laboratorio=datos.lab_b)
    assert cuerpo["total"] == 2


@pytest.mark.parametrize("quien", ["soporte", "ana"])
async def test_solo_el_administrador(client, datos, quien):
    response = await client.get(RUTA, headers=datos.cabeceras[quien])
    assert response.status_code == 403


async def test_sin_sesion(client, datos):
    response = await client.get(RUTA)
    assert response.status_code == 401


def test_las_fechas_del_servidor_van_en_milisegundos():
    """La base redondea a milisegundos: con más precisión, lo respondido al guardar
    podría diferir 1 ms de lo que se lee después."""
    for _ in range(50):
        assert utcnow().microsecond % 1000 == 0


async def test_coincide_con_lo_que_registra_la_app(client, datos):
    """Los usos creados por el flujo del alumno aparecen tal cual, una sola vez.

    Se repite varias veces: una diferencia de redondeo solo aparece en algunos instantes.
    """
    alumno = datos.cabeceras["ana"]
    creados = []
    for vuelta in range(8):
        clave = f"clave-{datos.marca}-{vuelta}"
        # La app reintenta con la misma clave si no recibió respuesta.
        primero = await client.post(
            "/api/v1/usos",
            json={"qrToken": datos.qr["b1"], "idempotencyKey": clave},
            headers=alumno,
        )
        repetido = await client.post(
            "/api/v1/usos",
            json={"qrToken": datos.qr["b1"], "idempotencyKey": clave},
            headers=alumno,
        )
        assert primero.status_code == 200, primero.text
        assert repetido.json() == primero.json()
        creado = primero.json()

        cuerpo = await _pedir(client, datos, equipoId=datos.equipos["b1"])
        (nuevo,) = [i for i in cuerpo["items"] if i["id"] == creado["id"]]
        assert nuevo["inicio"] == creado["inicio"]
        assert nuevo["fin"] is None and nuevo["estado"] == "ACTIVO"

        finalizado = await client.patch(f"/api/v1/usos/{creado['id']}/finalizar", headers=alumno)
        assert finalizado.status_code == 200, finalizado.text
        creados.append(finalizado.json())

    cuerpo = await _pedir(
        client, datos, equipoId=datos.equipos["b1"], alumnoId=datos.alumnos["ana"]
    )
    assert cuerpo["total"] == len(creados)
    filas = {fila["id"]: fila for fila in cuerpo["items"]}
    for uso in creados:
        for campo in ("id", "inicio", "fin", "estado", "equipoId", "alumnoId"):
            assert filas[uso["id"]][campo] == uso[campo], campo
    mios = (await client.get("/api/v1/usos/mis-registros", headers=alumno)).json()
    todos = (await _pedir(client, datos, alumnoId=datos.alumnos["ana"]))["items"]
    # Lo que ve el alumno y lo que ve el administrador es lo mismo.
    assert [(u["id"], u["inicio"], u["fin"]) for u in mios] == [
        (u["id"], u["inicio"], u["fin"]) for u in todos
    ]
