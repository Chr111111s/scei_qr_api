"""HU-AD-11: exportar a PDF o CSV el historial de uso y las incidencias filtradas."""

import base64
import csv
import re
import zlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from io import BytesIO, StringIO
from time import time_ns

import pytest
from openpyxl import load_workbook
from sqlalchemy import delete

from app.application.services import exportacion_service
from app.core.config import settings
from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, EstadoUso, Rol, TipoIncidencia
from app.infrastructure.db.base import utcnow
from app.infrastructure.db.models import Equipo, Incidencia, IncidenciaCambio, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine

USOS = "/api/v1/usos/historial"
INCIDENCIAS = "/api/v1/incidencias/supervision"
CLAVE = "Password123!"
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia
ZONA = -360  # UTC-06:00
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
H = timedelta(hours=1)


@pytest.fixture(autouse=True)
def _sin_cierre_automatico(monkeypatch):
    """Los usos son de fechas fijas y uno sigue en curso: aquí no se prueba HU-AL-04."""
    monkeypatch.setattr(settings, "uso_max_horas", 1_000_000)


@dataclass
class _Datos:
    marca: str
    lab: str
    base: datetime
    ahora: datetime
    usuarios: dict[str, int]
    equipos: dict[str, int]
    usos: dict[str, int]
    incidencias: dict[str, int]
    cabeceras: dict[str, dict[str, str]]

    def local(self, utc: datetime) -> datetime:
        return utc + timedelta(minutes=ZONA)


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
    lab = f"Lab Exporta {marca}"
    # Un día propio, lejos de los datos de otras pruebas; mediodía UTC = 06:00 local.
    base = datetime(1990, 1, 1, 12) + timedelta(days=(int(marca) // 1000) % 9000)
    ahora = utcnow()
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            "admin": Usuario(
                username=f"ex-{marca}-admin",
                password_hash=clave,
                full_name=f"Admin Exporta {marca}",
                rol=Rol.ADMIN,
                activo=True,
            ),
            "ana": Usuario(
                username=f"ex-{marca}-ana",
                password_hash=clave,
                full_name=f"Ána Núñez {marca}",
                matricula=f"E{marca}A",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            "jose": Usuario(
                username=f"ex-{marca}-jose",
                password_hash=clave,
                full_name=f"José Pérez {marca}",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            # Un nombre que Excel tomaría por fórmula, con comas y comillas.
            "eva": Usuario(
                username=f"ex-{marca}-eva",
                password_hash=clave,
                full_name=f'=1+1, "Eva" {marca}',
                matricula=f"E{marca}E",
                rol=Rol.ALUMNO,
                activo=True,
            ),
            "t1": Usuario(
                username=f"ex-{marca}-t1",
                password_hash=clave,
                full_name=f"Beto Soporte {marca}",
                rol=Rol.SOPORTE,
                activo=True,
            ),
            "t2": Usuario(
                username=f"ex-{marca}-t2",
                password_hash=clave,
                full_name=f"Ágata Baja {marca}",
                rol=Rol.SOPORTE,
                activo=False,
            ),
        }
        equipos = {
            nombre: Equipo(
                codigo=f"EX-{marca}-{nombre.upper()}",
                nombre=f"Equipo {nombre}",
                ubicacion="Fila 1",
                laboratorio=lab,
                qr_token=f"ex-{marca}-{nombre}",
                activo=True,
            )
            for nombre in ("e1", "e2")
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.flush()

        # nombre: (equipo, alumno, desde la base, duración o None si sigue en curso)
        casos_uso = {
            "u1": ("e1", "ana", timedelta(0), timedelta(seconds=45)),
            "u2": ("e2", "eva", 1 * H, timedelta(minutes=12)),
            "u3": ("e1", "jose", 2 * H, timedelta(minutes=65)),
            # 23:00 local; termina a la 01:00 del día siguiente.
            "u4": ("e2", "ana", 17 * H, 2 * H),
            "u5": ("e1", "jose", 30 * H, None),
        }
        usos = {}
        for nombre, (equipo, alumno, desde, dura) in casos_uso.items():
            inicio = base + desde
            usos[nombre] = Uso(
                alumno_id=usuarios[alumno].id,
                equipo_id=equipos[equipo].id,
                inicio=inicio,
                fin=None if dura is None else inicio + dura,
                estado=EstadoUso.ACTIVO if dura is None else EstadoUso.FINALIZADO,
            )
        session.add_all(usos.values())

        # nombre: (equipo, alumno, técnico, estado, horas desde el reporte, tardó, texto)
        casos_incidencia = {
            "p1": ("e1", "ana", None, PENDIENTE, 80, None, 'Pantalla "rota", parpadea\nlínea 2'),
            "e1": ("e2", "jose", "t1", EN_ATENCION, 30, None, "Sin red"),
            "p2": ("e2", "eva", None, PENDIENTE, 2, None, "=CMD()"),
            "r1": ("e1", "eva", "t2", RESUELTA, 100, 3, "No enciende"),
        }
        incidencias = {}
        for nombre, (
            equipo,
            alumno,
            tecnico,
            estado,
            horas,
            tardo,
            texto,
        ) in casos_incidencia.items():
            creada = ahora - timedelta(hours=horas)
            fila = Incidencia(
                equipo_id=equipos[equipo].id,
                reportada_por_id=usuarios[alumno].id,
                atendida_por_id=usuarios[tecnico].id if tecnico else None,
                tipo=TipoIncidencia.RED,
                titulo="Falla",
                descripcion=texto,
                estado=estado,
                solucion="Cable, nuevo" if estado == RESUELTA else None,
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
                        creado_en=creada + tardo * H,
                    )
                )
            incidencias[nombre] = fila
        await session.commit()
        ids_usuarios = {k: v.id for k, v in usuarios.items()}
        ids_equipos = {k: v.id for k, v in equipos.items()}
        ids_usos = {k: v.id for k, v in usos.items()}
        ids_incidencias = {k: v.id for k, v in incidencias.items()}
    cabeceras = {
        nombre: await _cabeceras(client, f"ex-{marca}-{nombre}")
        for nombre in ("admin", "ana", "t1")
    }
    yield _Datos(
        marca,
        lab,
        base,
        ahora,
        ids_usuarios,
        ids_equipos,
        ids_usos,
        ids_incidencias,
        cabeceras,
    )
    await engine.dispose()
    async with SessionLocal() as session:
        equipos_ids = list(ids_equipos.values())
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id.in_(equipos_ids)))
        await session.execute(delete(Uso).where(Uso.equipo_id.in_(equipos_ids)))
        await session.execute(delete(Equipo).where(Equipo.id.in_(equipos_ids)))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids_usuarios.values())))
        await session.commit()


async def _exportar(client, datos: _Datos, ruta: str, formato="csv", **params):
    response = await client.get(
        f"{ruta}/exportar",
        params={"formato": formato, "zona": ZONA, **params},
        headers=datos.cabeceras["admin"],
    )
    assert response.status_code == 200, response.text
    return response


def _leer_csv(response) -> tuple[str, dict[str, list[str]], list[str], list[list[str]]]:
    """Título, encabezado (clave: valores), columnas y filas."""
    assert response.content.startswith(b"\xef\xbb\xbf")
    lineas = list(csv.reader(StringIO(response.content.decode("utf-8-sig"), newline="")))
    vacia = lineas.index([])
    encabezado: dict[str, list[str]] = {}
    for clave, *valor in lineas[1:vacia]:
        encabezado.setdefault(clave, []).extend(valor)
    return lineas[0][0], encabezado, lineas[vacia + 1], lineas[vacia + 2 :]


def _texto_pdf(pdf: bytes) -> bytes:
    """El PDF va comprimido (ASCII85 + Flate): se descomprime cada flujo."""
    assert pdf.startswith(b"%PDF-") and pdf.rstrip().endswith(b"%%EOF")
    partes = []
    for flujo in re.findall(rb"stream\r?\n(.*?)\s*endstream", pdf, re.S):
        datos = flujo.strip()
        if datos.endswith(b"~>"):
            datos = base64.a85decode(datos[:-2])
        try:
            partes.append(zlib.decompress(datos))
        except zlib.error:
            partes.append(datos)
    return b"\n".join(partes)


def _fecha(valor: datetime) -> str:
    return valor.strftime("%d/%m/%Y")


async def test_historial_csv_con_encabezado(client, datos):
    response = await _exportar(client, datos, USOS, laboratorio=datos.lab, dir="asc")
    assert response.headers["content-type"] == "text/csv; charset=utf-8"
    titulo, encabezado, columnas, filas = _leer_csv(response)
    assert titulo == "Historial de uso de equipos"
    generado = encabezado["Generado"][0]
    assert generado.endswith("(hora local UTC-06:00)")
    momento = datetime.strptime(generado[:16], "%d/%m/%Y %H:%M")
    assert abs(momento - datos.local(utcnow())) < timedelta(minutes=2)
    assert encabezado["Generado por"] == [f"Admin Exporta {datos.marca}"]
    assert encabezado["Laboratorio"] == [datos.lab]
    assert encabezado["Orden"] == ["Inicio, ascendente"]
    assert encabezado["Total de registros"] == ["5"]
    assert "Filtros" not in encabezado
    assert columnas == [
        "Equipo",
        "Laboratorio",
        "Alumno",
        "Matrícula",
        "Fecha",
        "Inicio",
        "Fin",
        "Duración",
    ]
    dia = datos.local(datos.base)
    siguiente = dia + timedelta(days=1)
    m = datos.marca
    e1, e2, lab = f"EX-{m}-E1", f"EX-{m}-E2", datos.lab
    ana, jose, eva = f"Ána Núñez {m}", f"José Pérez {m}", f'\'=1+1, "Eva" {m}'
    hoy, manana = _fecha(dia), _fecha(siguiente)
    assert filas == [
        [e1, lab, ana, f"E{m}A", hoy, "06:00", "06:00", "45 s"],
        # Lo que parece fórmula se escapa con un apóstrofo.
        [e2, lab, eva, f"E{m}E", hoy, "07:00", "07:12", "12 min"],
        [e1, lab, jose, "—", hoy, "08:00", "09:05", "1 h 05 min"],
        [e2, lab, ana, f"E{m}A", hoy, "23:00", f"01:00 ({manana})", "2 h 00 min"],
        [e1, lab, jose, "—", manana, "12:00", "En curso", "—"],
    ]


async def test_historial_igual_que_la_pantalla(client, datos):
    """Mismas filas y mismo orden que la tabla, con cada filtro y orden."""
    casos = [
        {"laboratorio": datos.lab},
        {"laboratorio": datos.lab, "orden": "duracion", "dir": "desc"},
        {"laboratorio": datos.lab, "orden": "alumno", "dir": "asc"},
        {"equipoId": datos.equipos["e2"]},
        {"alumnoId": datos.usuarios["ana"]},
        {"alumno": f"Pérez {datos.marca}"},
    ]
    for params in casos:
        pantalla = await client.get(
            USOS, params={**params, "tamano": 100}, headers=datos.cabeceras["admin"]
        )
        esperados = [
            (u["equipo"]["codigo"], u["alumno"]["fullName"].lstrip("="))
            for u in pantalla.json()["items"]
        ]
        _, encabezado, _, filas = _leer_csv(await _exportar(client, datos, USOS, **params))
        assert [(f[0], f[2].lstrip("'=")) for f in filas] == esperados, params
        assert encabezado["Total de registros"] == [str(pantalla.json()["total"])]


async def test_historial_filtros_legibles(client, datos):
    _, encabezado, _, filas = _leer_csv(
        await _exportar(
            client,
            datos,
            USOS,
            laboratorio=f"  {datos.lab} ",
            equipoId=datos.equipos["e1"],
            alumnoId=datos.usuarios["ana"],
            alumno=" Núñez ",
            desde=(datos.base - timedelta(hours=6)).isoformat() + "Z",
            hasta=(datos.base + timedelta(hours=42)).isoformat() + "Z",
            orden="equipo",
            dir="desc",
        )
    )
    dia = datos.local(datos.base)
    assert encabezado["Laboratorio"] == [datos.lab]
    assert encabezado["Equipo"] == [f"EX-{datos.marca}-E1 (Equipo e1)"]
    assert encabezado["Alumno"] == [f"Ána Núñez {datos.marca} (E{datos.marca}A)"]
    assert encabezado["Búsqueda de alumno"] == ['"Núñez"']
    assert encabezado["Fecha de inicio"] == [
        f"Del {_fecha(dia)} al {_fecha(dia + timedelta(days=1))}"
    ]
    assert encabezado["Orden"] == ["Equipo, descendente"]
    assert len(filas) == 1


@pytest.mark.parametrize(
    ("desde", "hasta", "texto"),
    [
        (-6, 18, "{0}"),
        (-6, None, "Desde el {0}"),
        (None, 18, "Hasta el {0}"),
    ],
)
async def test_historial_un_solo_dia_o_un_limite(client, datos, desde, hasta, texto):
    params = {"laboratorio": datos.lab}
    if desde is not None:
        params["desde"] = (datos.base + desde * H).isoformat() + "Z"
    if hasta is not None:
        params["hasta"] = (datos.base + hasta * H).isoformat() + "Z"
    _, encabezado, _, _ = _leer_csv(await _exportar(client, datos, USOS, **params))
    assert encabezado["Fecha de inicio"] == [texto.format(_fecha(datos.local(datos.base)))]


async def test_sin_filtros(client, datos):
    _, encabezado, _, _ = _leer_csv(await _exportar(client, datos, USOS))
    assert encabezado["Filtros"] == ["Sin filtros"]
    assert encabezado["Orden"] == ["Inicio, descendente"]


async def test_nombre_del_archivo(client, datos):
    for formato, tipo in (
        ("csv", "text/csv; charset=utf-8"),
        ("pdf", "application/pdf"),
        ("xlsx", XLSX),
    ):
        response = await _exportar(client, datos, USOS, formato, laboratorio=datos.lab)
        assert response.headers["content-type"] == tipo
        assert response.headers["cache-control"] == "no-store"
        disposicion = response.headers["content-disposition"]
        nombre = disposicion.removeprefix('attachment; filename="').removesuffix('"')
        assert nombre.startswith("historial-uso-") and nombre.endswith(f".{formato}")
        sello = datetime.strptime(nombre[14 : -len(formato) - 1], "%Y-%m-%d-%H%M")
        assert abs(sello - datos.local(utcnow())) < timedelta(minutes=2)
    response = await _exportar(client, datos, INCIDENCIAS, laboratorio=datos.lab)
    assert 'filename="incidencias-' in response.headers["content-disposition"]


async def test_historial_pdf(client, datos):
    response = await _exportar(client, datos, USOS, "pdf", laboratorio=datos.lab)
    assert b"(Total de registros" not in response.content  # comprimido
    pdf = _texto_pdf(response.content)
    for texto in (
        b"Historial de uso de equipos",
        b"hora local UTC-06:00",
        f"Admin Exporta {datos.marca}".encode(),
        # Los códigos muy largos se parten en el guion para caber en la columna.
        f"EX-{datos.marca}-".encode(),
        b"Total de registros:",
        b"En curso",
        b"1 h 05 min",
        b"P\\341gina 1",
    ):
        assert texto in pdf, texto


async def test_pdf_sin_registros(client, datos):
    response = await _exportar(client, datos, INCIDENCIAS, "pdf", laboratorio=f"Nada {datos.marca}")
    assert b"registro cumple los filtros" in _texto_pdf(response.content)
    _, encabezado, _, filas = _leer_csv(
        await _exportar(client, datos, INCIDENCIAS, laboratorio=f"Nada {datos.marca}")
    )
    assert filas == [] and encabezado["Total de registros"] == ["0"]


async def test_supervision_csv(client, datos):
    titulo, encabezado, columnas, filas = _leer_csv(
        await _exportar(client, datos, INCIDENCIAS, laboratorio=datos.lab)
    )
    assert titulo == "Supervisión de incidencias"
    assert encabezado["Orden"] == ["Atrasadas primero (por defecto)"]
    assert encabezado["Total de registros"] == ["4"]
    assert columnas == [
        "Folio",
        "Equipo",
        "Laboratorio",
        "Alumno",
        "Matrícula",
        "Técnico",
        "Estado",
        "Reportada",
        "Antigüedad",
        "Descripción",
        "Solución",
    ]
    por_folio = {f[0]: f for f in filas}

    def fila(nombre: str) -> list[str]:
        return next(
            f
            for folio, f in por_folio.items()
            if folio.endswith(f"-{datos.incidencias[nombre]:04d}")
        )

    # Lo atrasado primero, como en la pantalla.
    assert [f[0] for f in filas] == [fila(n)[0] for n in ("p1", "p2", "e1", "r1")]
    p1 = fila("p1")
    reporte = datos.local(datos.ahora - 80 * H)
    assert p1[1:9] == [
        f"EX-{datos.marca}-E1",
        datos.lab,
        f"Ána Núñez {datos.marca}",
        f"E{datos.marca}A",
        "Sin asignar",
        "Pendiente",
        reporte.strftime("%d/%m/%Y %H:%M"),
        "3 d 8 h · Crítica",
    ]
    # Comillas, comas y saltos de línea se conservan.
    assert p1[9:] == ['Pantalla "rota", parpadea\nlínea 2', ""]
    assert fila("e1")[5] == f"Beto Soporte {datos.marca}"
    assert fila("e1")[8] == "1 d 6 h · Atrasada"
    assert fila("p2")[8] == "2 h"
    assert fila("p2")[9] == "'=CMD()"
    r1 = fila("r1")
    assert r1[5:9] == [
        f"Ágata Baja {datos.marca}",
        "Resuelta",
        datos.local(datos.ahora - 100 * H).strftime("%d/%m/%Y %H:%M"),
        "Resuelta en 3 h",
    ]
    assert r1[10] == "Cable, nuevo"


async def test_supervision_igual_que_la_pantalla(client, datos):
    casos = [
        {"laboratorio": datos.lab, "orden": "antiguedad", "dir": "desc"},
        {"laboratorio": datos.lab, "orden": "alumno", "dir": "asc"},
        {"laboratorio": datos.lab, "estado": "PENDIENTE"},
        {"laboratorio": datos.lab, "sinAsignar": "true"},
        {"laboratorio": datos.lab, "atrasadas": "true"},
        {"tecnicoId": datos.usuarios["t2"]},
    ]
    for params in casos:
        pantalla = await client.get(
            INCIDENCIAS, params={**params, "tamano": 100}, headers=datos.cabeceras["admin"]
        )
        esperados = [i["folio"] for i in pantalla.json()["items"]]
        _, _, _, filas = _leer_csv(await _exportar(client, datos, INCIDENCIAS, **params))
        assert [f[0] for f in filas] == esperados, params


async def test_supervision_filtros_legibles(client, datos):
    _, encabezado, _, filas = _leer_csv(
        await _exportar(
            client,
            datos,
            INCIDENCIAS,
            estado="RESUELTA",
            laboratorio=datos.lab,
            tecnicoId=datos.usuarios["t2"],
            atrasadas="false",
            orden="antiguedad",
            dir="desc",
        )
    )
    assert encabezado["Estado"] == ["Resuelta"]
    assert encabezado["Laboratorio"] == [datos.lab]
    assert encabezado["Técnico"] == [f"Ágata Baja {datos.marca} (baja)"]
    assert "Solo atrasadas" not in encabezado
    assert encabezado["Orden"] == ["Antigüedad, descendente"]
    assert len(filas) == 1
    _, encabezado, _, _ = _leer_csv(
        await _exportar(
            client,
            datos,
            INCIDENCIAS,
            laboratorio=datos.lab,
            sinAsignar="true",
            atrasadas="true",
            desde=(datos.ahora - 200 * H).isoformat() + "Z",
            hasta=(datos.ahora + 2 * H).isoformat() + "Z",
        )
    )
    assert encabezado["Técnico"] == ["Sin asignar"]
    assert encabezado["Solo atrasadas"] == ["Sí (abiertas con 24 h o más)"]
    assert encabezado["Fecha de reporte"][0].startswith("Del ")
    assert encabezado["Orden"] == ["Atrasadas primero (por defecto)"]


async def test_supervision_pdf_sin_textos_largos(client, datos):
    pdf = _texto_pdf(
        (await _exportar(client, datos, INCIDENCIAS, "pdf", laboratorio=datos.lab)).content
    )
    assert b"Supervisi\\363n de incidencias" in pdf
    assert b"Folio" in pdf and b"Cr\\355tica" in pdf
    # Descripción y solución solo van en el CSV.
    assert b"Descripci" not in pdf and b"Cable, nuevo" not in pdf


async def test_limite_de_registros(client, datos, monkeypatch):
    monkeypatch.setattr(exportacion_service, "MAX_FILAS", 4)
    _, encabezado, _, _ = _leer_csv(
        await _exportar(client, datos, INCIDENCIAS, laboratorio=datos.lab)
    )
    assert encabezado["Total de registros"] == ["4"]
    # El historial del laboratorio tiene 5: no se exporta a medias.
    response = await client.get(
        f"{USOS}/exportar",
        params={"formato": "pdf", "laboratorio": datos.lab},
        headers=datos.cabeceras["admin"],
    )
    assert response.status_code == 400
    assert response.json()["message"] == (
        "Son demasiados registros (5). Acota los filtros para exportar hasta 4."
    )


@pytest.mark.parametrize(
    ("ruta", "params"),
    [
        (USOS, {}),
        (USOS, {"formato": "docx"}),
        (USOS, {"formato": "csv", "zona": 841}),
        (USOS, {"formato": "csv", "zona": -841}),
        (USOS, {"formato": "csv", "orden": "nombre"}),
        (USOS, {"formato": "csv", "desde": "ayer"}),
        (USOS, {"formato": "csv", "alumno": "a\x00b"}),
        (INCIDENCIAS, {"formato": "pdf", "tecnicoId": 1, "sinAsignar": "true"}),
        (INCIDENCIAS, {"formato": "pdf", "estado": "CERRADA"}),
        (
            INCIDENCIAS,
            {
                "formato": "pdf",
                "desde": "2026-03-02T00:00:00Z",
                "hasta": "2026-03-01T00:00:00Z",
            },
        ),
    ],
)
async def test_parametros_invalidos(client, datos, ruta, params):
    response = await client.get(f"{ruta}/exportar", params=params, headers=datos.cabeceras["admin"])
    assert response.status_code == 400, response.text


@pytest.mark.parametrize("ruta", [USOS, INCIDENCIAS])
@pytest.mark.parametrize("quien", ["t1", "ana"])
async def test_solo_el_administrador(client, datos, ruta, quien):
    response = await client.get(
        f"{ruta}/exportar", params={"formato": "csv"}, headers=datos.cabeceras[quien]
    )
    assert response.status_code == 403


@pytest.mark.parametrize("ruta", [USOS, INCIDENCIAS])
async def test_sin_sesion(client, datos, ruta):
    response = await client.get(f"{ruta}/exportar", params={"formato": "csv"})
    assert response.status_code == 401


def _leer_xlsx(response):
    """La hoja, la fila de títulos y las filas de datos como texto."""
    assert response.headers["content-type"] == XLSX
    hoja = load_workbook(BytesIO(response.content)).active
    filas = [list(f) for f in hoja.iter_rows(values_only=True)]
    titulos = filas.index([None] * hoja.max_column) + 2
    return hoja, titulos, filas[titulos:]


async def test_historial_excel(client, datos):
    params = {"laboratorio": datos.lab, "dir": "asc"}
    _, encabezado, columnas, filas_csv = _leer_csv(await _exportar(client, datos, USOS, **params))
    hoja, titulos, filas = _leer_xlsx(await _exportar(client, datos, USOS, "xlsx", **params))
    assert hoja.title == "Historial de uso de equipos"
    assert hoja["A1"].value == "Historial de uso de equipos"
    assert hoja["A1"].font.bold and "A1:H1" in hoja.merged_cells
    # Mismo encabezado que el CSV, con la etiqueta en negritas.
    assert [(hoja.cell(f, 1).value, hoja.cell(f, 2).value) for f in range(2, titulos - 1)] == [
        (clave, valor[0]) for clave, valor in encabezado.items()
    ]
    assert all(hoja.cell(f, 1).font.bold for f in range(2, titulos - 1))
    assert [c.value for c in hoja[titulos]] == columnas
    assert all(c.font.bold and c.fill.fgColor.rgb.endswith("1F3A5F") for c in hoja[titulos])
    # Mismas filas que el CSV; aquí lo que parece fórmula queda como texto, sin apóstrofo.
    assert filas == [[v.removeprefix("'") for v in f] for f in filas_csv]
    eva = hoja.cell(titulos + 2, 3)
    assert eva.value.startswith("=1+1") and eva.data_type == "s"
    # Las fechas y horas siguen siendo texto, como en la pantalla.
    assert all(hoja.cell(titulos + 1, c).data_type == "s" for c in (5, 6, 7))
    # Ninguna columna corta su texto más largo.
    for columna, letra in enumerate("ABCDEFGH"):
        largo = max(len(str(f[columna])) for f in [columnas, *filas])
        assert hoja.column_dimensions[letra].width >= largo, letra
    assert hoja.column_dimensions["A"].width >= len("Total de registros")
    assert hoja.freeze_panes == f"A{titulos + 1}"
    assert hoja.auto_filter.ref == f"A{titulos}:H{titulos + 5}"
    assert hoja.page_setup.orientation == "landscape"


async def test_supervision_excel(client, datos):
    hoja, titulos, filas = _leer_xlsx(
        await _exportar(client, datos, INCIDENCIAS, "xlsx", laboratorio=datos.lab)
    )
    assert hoja.title == "Supervisión de incidencias"
    assert [c.value for c in hoja[titulos]][-2:] == ["Descripción", "Solución"]
    por_texto = {f[9]: (n, f) for n, f in enumerate(filas)}
    numero, p1 = por_texto['Pantalla "rota", parpadea\nlínea 2']
    assert p1[10] is None or p1[10] == ""
    assert hoja.cell(titulos + 1 + numero, 10).alignment.wrap_text
    assert "=CMD()" in por_texto
    assert hoja.cell(titulos + 1 + por_texto["=CMD()"][0], 10).data_type == "s"
    assert any(f[10] == "Cable, nuevo" for f in filas)
    assert all(hoja.column_dimensions[c].width <= 50 for c in "ABCDEFGHIJK")


async def test_excel_sin_registros(client, datos):
    hoja, titulos, filas = _leer_xlsx(
        await _exportar(client, datos, USOS, "xlsx", laboratorio=f"Nada {datos.marca}")
    )
    assert filas == []
    assert hoja.cell(titulos - 2, 2).value == "0"


def test_excel_anchos_de_columna():
    """Ancho del renglón más largo, con tope; la columna A cabe sus etiquetas."""
    from app.domain.entities import TablaExportable
    from app.infrastructure.exports.tabla import TablaExporter

    tabla = TablaExportable(
        titulo="Prueba",
        generado="hoy",
        autor="Yo",
        filtros=[],
        orden="Folio",
        columnas=["A", "Largo", "Varias"],
        filas=[["x", "y" * 200, "corto\n" + "z" * 30 + "\nfin"]],
        anchos=[1, 1, 1],
    )
    hoja = load_workbook(BytesIO(TablaExporter().xlsx(tabla))).active
    assert hoja.column_dimensions["A"].width >= len("Total de registros")
    assert hoja.column_dimensions["B"].width == 50
    assert 30 <= hoja.column_dimensions["C"].width <= 34
