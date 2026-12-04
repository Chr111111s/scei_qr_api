"""HU-AD-06 / HU-AL-03: el token del QR nunca sale de la API en JSON.

El token es la prueba de que el alumno está frente a la computadora (`POST /usos` lo pide).
El alumno y soporte lo obtienen solo escaneando la etiqueta; el QR del administrador lo
dibuja el servidor. Si una respuesta lo devolviera, se podría registrar uso desde fuera.
"""

import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from time import time_ns

import pytest
from sqlalchemy import delete, select

from app.core.security import hash_password
from app.domain.enums import Rol
from app.infrastructure.db.models import Equipo, Incidencia, Uso, Usuario
from app.infrastructure.db.session import SessionLocal, engine
from app.main import app
from tests.qr_token import qr_de

CLAVE = "Password123!"
PNG_1X1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de000000"
    "0c49444154789c63f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)
# Respuestas binarias: el QR va dibujado, no como texto.
BINARIAS = ("image/", "application/pdf", "application/vnd.openxmlformats")


@dataclass
class _Escenario:
    tokens: dict[str, str]  # rol -> access token
    ids: dict[str, int]  # parámetros de ruta
    qr: str
    respuestas: list = field(default_factory=list)


def _cab(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _todos_los_qr() -> set[str]:
    async with SessionLocal() as session:
        return set((await session.execute(select(Equipo.qr_token))).scalars())


def _expone(response, qrs: set[str]) -> str | None:
    """Devuelve qué filtró la respuesta, o None si no trae ningún token."""
    tipo = response.headers.get("content-type", "")
    if tipo.startswith(BINARIAS):
        return None
    texto = response.text
    if "qrToken" in texto or "qr_token" in texto:
        return "campo qrToken"
    # Los errores repiten la ruta pedida: el token que ya venía en la URL no es una fuga.
    pedido = str(response.request.url)
    for qr in qrs:
        if qr in texto and qr not in pedido:
            return f"token {qr}"
    return None


@pytest.fixture
async def escenario(client) -> AsyncIterator[_Escenario]:
    """Equipo con un uso activo y una incidencia tomada: aparece en todas las consultas."""
    await engine.dispose()
    marca = str(time_ns())
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        cuentas = {
            nombre: Usuario(
                username=f"qr06-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in (
                ("alumno", Rol.ALUMNO),
                ("soporte", Rol.SOPORTE),
                ("admin", Rol.ADMIN),
            )
        }
        session.add_all(cuentas.values())
        await session.commit()
        user_ids = {n: u.id for n, u in cuentas.items()}

    tokens = {}
    for nombre in cuentas:
        r = await client.post(
            "/api/v1/auth/login",
            json={"username": f"qr06-{marca}-{nombre}", "password": CLAVE},
        )
        assert r.status_code == 200, r.text
        tokens[nombre] = r.json()["accessToken"]

    equipo_id = uso_id = incidencia_id = None
    try:
        respuestas = []
        creado = await client.post(
            "/api/v1/equipos",
            headers=_cab(tokens["admin"]),
            json={
                "codigo": f"QR06-{marca}",
                "nombre": "Equipo QR",
                "ubicacion": "Fila 1",
                "laboratorio": f"Lab QR06 {marca}",
            },
        )
        assert creado.status_code == 201, creado.text
        respuestas.append(("POST /equipos", creado))
        equipo_id = creado.json()["id"]
        qr = await qr_de(equipo_id)

        editado = await client.patch(
            f"/api/v1/equipos/{equipo_id}",
            headers=_cab(tokens["admin"]),
            json={"descripcion": "Editado"},
        )
        assert editado.status_code == 200, editado.text
        respuestas.append(("PATCH /equipos/{id}", editado))

        escaneado = await client.get(f"/api/v1/equipos/qr/{qr}", headers=_cab(tokens["alumno"]))
        assert escaneado.status_code == 200, escaneado.text
        respuestas.append(("GET /equipos/qr/{token} (alumno)", escaneado))

        uso = await client.post(
            "/api/v1/usos", headers=_cab(tokens["alumno"]), json={"qrToken": qr}
        )
        assert uso.status_code == 200, uso.text
        respuestas.append(("POST /usos", uso))
        uso_id = uso.json()["id"]

        reporte = await client.post(
            "/api/v1/incidencias",
            headers=_cab(tokens["alumno"]),
            data={"equipoId": str(equipo_id), "titulo": "Falla", "descripcion": "No enciende"},
            files={"foto": ("f.png", PNG_1X1, "image/png")},
        )
        assert reporte.status_code == 200, reporte.text
        respuestas.append(("POST /incidencias", reporte))
        incidencia_id = reporte.json()["id"]

        tomada = await client.patch(
            f"/api/v1/incidencias/{incidencia_id}/tomar", headers=_cab(tokens["soporte"])
        )
        assert tomada.status_code == 200, tomada.text
        respuestas.append(("PATCH /incidencias/{id}/tomar", tomada))

        yield _Escenario(
            tokens=tokens,
            ids={
                "equipment_id": equipo_id,
                "incident_id": incidencia_id,
                "usage_id": uso_id,
                "user_id": user_ids["alumno"],
                "qr_token": qr,
            },
            qr=qr,
            respuestas=respuestas,
        )
    finally:
        async with SessionLocal() as session:
            if incidencia_id is not None:
                await session.execute(delete(Incidencia).where(Incidencia.id == incidencia_id))
            if uso_id is not None:
                await session.execute(delete(Uso).where(Uso.id == uso_id))
            if equipo_id is not None:
                await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
            await session.execute(delete(Usuario).where(Usuario.id.in_(user_ids.values())))
            await session.commit()


def _rutas_get() -> list[str]:
    return [
        ruta
        for ruta, operaciones in app.openapi()["paths"].items()
        if "get" in operaciones and ruta != "/api/v1/health"
    ]


def _concreta(ruta: str, ids: dict[str, int | str]) -> str:
    def valor(m: re.Match) -> str:
        nombre = m.group(1)
        assert nombre in ids, f"Falta un valor de prueba para {{{nombre}}} en {ruta}"
        return str(ids[nombre])

    return re.sub(r"\{([^}]+)\}", valor, ruta)


async def test_ninguna_consulta_devuelve_el_token(client, escenario) -> None:
    qrs = await _todos_los_qr()
    fugas = []
    exitosas = 0
    for rol, token in escenario.tokens.items():
        for ruta in _rutas_get():
            r = await client.get(_concreta(ruta, escenario.ids), headers=_cab(token))
            exitosas += r.status_code == 200
            if (fuga := _expone(r, qrs)) is not None:
                fugas.append(f"{rol} GET {ruta}: {fuga}")
    assert fugas == []
    # El barrido de verdad consulta datos (no solo recibe 403/404).
    assert exitosas >= 20


async def test_las_escrituras_no_devuelven_el_token(client, escenario) -> None:
    qrs = await _todos_los_qr()
    fugas = [n for n, r in escenario.respuestas if _expone(r, qrs) is not None]
    assert fugas == []

    for nombre, r in [
        (
            "finalizar",
            await client.patch(
                f"/api/v1/usos/{escenario.ids['usage_id']}/finalizar",
                headers=_cab(escenario.tokens["alumno"]),
            ),
        ),
        (
            "resolver",
            await client.patch(
                f"/api/v1/incidencias/{escenario.ids['incident_id']}/solucion",
                headers=_cab(escenario.tokens["soporte"]),
                json={"solucion": "Se cambió la fuente"},
            ),
        ),
        (
            "nota",
            await client.post(
                f"/api/v1/incidencias/{escenario.ids['incident_id']}/notas",
                headers=_cab(escenario.tokens["soporte"]),
                json={"texto": "Revisar en una semana"},
            ),
        ),
    ]:
        assert r.status_code in (200, 201), f"{nombre}: {r.text}"
        assert _expone(r, qrs) is None, nombre


async def test_las_consultas_con_el_equipo_si_lo_incluyen(client, escenario) -> None:
    """Para que el barrido valga: estas respuestas traen el equipo, solo que sin token."""
    alumno = _cab(escenario.tokens["alumno"])
    admin = _cab(escenario.tokens["admin"])
    codigo = (
        await client.get(f"/api/v1/equipos/{escenario.ids['equipment_id']}", headers=admin)
    ).json()["codigo"]
    for ruta, cab in [
        ("/api/v1/usos/mis-registros", alumno),
        ("/api/v1/incidencias/mis-reportes", alumno),
        ("/api/v1/usos/historial", admin),
        ("/api/v1/incidencias/supervision", admin),
        (f"/api/v1/equipos?q={codigo}", admin),
    ]:
        r = await client.get(ruta, headers=cab)
        assert r.status_code == 200, r.text
        assert codigo in r.text, ruta
        assert escenario.qr not in r.text, ruta


@pytest.mark.parametrize("rol", ["alumno", "soporte"])
async def test_solo_el_admin_lista_y_consulta_equipos(client, escenario, rol) -> None:
    cab = _cab(escenario.tokens[rol])
    assert (await client.get("/api/v1/equipos", headers=cab)).status_code == 403
    detalle = await client.get(f"/api/v1/equipos/{escenario.ids['equipment_id']}", headers=cab)
    assert detalle.status_code == 403
    # Escanear sigue funcionando: así obtienen el equipo.
    escaneo = await client.get(f"/api/v1/equipos/qr/{escenario.qr}", headers=cab)
    assert escaneo.status_code == 200
    assert escaneo.json()["id"] == escenario.ids["equipment_id"]


async def test_el_admin_lista_y_consulta_equipos(client, escenario) -> None:
    cab = _cab(escenario.tokens["admin"])
    lista = await client.get("/api/v1/equipos", headers=cab)
    assert lista.status_code == 200
    assert all("qrToken" not in e for e in lista.json())
    detalle = await client.get(f"/api/v1/equipos/{escenario.ids['equipment_id']}", headers=cab)
    assert detalle.status_code == 200
    assert "qrToken" not in detalle.json()
    assert detalle.json()["id"] == escenario.ids["equipment_id"]


async def test_regenerar_no_devuelve_el_token_e_invalida_el_anterior(client, escenario) -> None:
    admin = _cab(escenario.tokens["admin"])
    equipo_id = escenario.ids["equipment_id"]
    r = await client.post(f"/api/v1/equipos/{equipo_id}/regenerar-qr", headers=admin)
    assert r.status_code == 201, r.text
    assert "qrToken" not in r.json()
    assert r.json()["id"] == equipo_id
    nuevo = await qr_de(equipo_id)
    assert nuevo != escenario.qr
    assert escenario.qr not in r.text and nuevo not in r.text
    alumno = _cab(escenario.tokens["alumno"])
    assert (
        await client.get(f"/api/v1/equipos/qr/{escenario.qr}", headers=alumno)
    ).status_code == 404
    assert (await client.get(f"/api/v1/equipos/qr/{nuevo}", headers=alumno)).status_code == 200


async def test_el_qr_del_admin_sigue_dibujandose(client, escenario) -> None:
    admin = _cab(escenario.tokens["admin"])
    equipo_id = escenario.ids["equipment_id"]
    png = await client.get(f"/api/v1/equipos/{equipo_id}/qr", headers=admin)
    assert png.status_code == 200
    assert png.headers["content-type"] == "image/png"
    assert png.content.startswith(b"\x89PNG")
    pdf = await client.get(f"/api/v1/equipos/{equipo_id}/qr?format=pdf", headers=admin)
    assert pdf.status_code == 200
    assert pdf.content.startswith(b"%PDF")
    svg = await client.get(f"/api/v1/equipos/{equipo_id}/qr?format=svg", headers=admin)
    assert svg.status_code == 200
    # El SVG es texto: dibuja el QR con rectángulos, sin el token legible.
    assert escenario.qr not in svg.text
