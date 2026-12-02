"""HU-ST-07 (historial del técnico, búsqueda) y HU-ST-09 (consulta por QR)."""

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

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia


@dataclass
class _Datos:
    marca: str
    equipos: dict[str, int]
    qr: dict[str, str]
    ids: dict[str, int]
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
    # Sin dígitos: así buscar un folio no coincide con el código del equipo.
    marca = "".join(chr(97 + int(d)) for d in str(time_ns()))
    roles = {"alumno": Rol.ALUMNO, "admin": Rol.ADMIN, "t1": Rol.SOPORTE, "t2": Rol.SOPORTE}
    clave = hash_password(CLAVE)
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"hq-{marca}-{nombre}",
                password_hash=clave,
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in roles.items()
        }
        equipos = {
            "a": Equipo(
                codigo=f"HQ-{marca}-ALFA",
                nombre="Equipo alfa",
                ubicacion="Fila A",
                laboratorio=f"Lab {marca} uno",
                qr_token=f"qr-{marca}-a",
            ),
            "b": Equipo(
                codigo=f"HQ-{marca}-BETA",
                nombre="Equipo 100%_beta",
                ubicacion="Fila B",
                laboratorio=f"Lab {marca} dos",
                qr_token=f"qr-{marca}-b",
            ),
            "baja": Equipo(
                codigo=f"HQ-{marca}-BAJA",
                nombre="Equipo dado de baja",
                ubicacion="Bodega",
                qr_token=f"qr-{marca}-baja",
                activo=False,
            ),
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.commit()
        ids = {nombre: usuario.id for nombre, usuario in usuarios.items()}
        equipo_ids = {nombre: equipo.id for nombre, equipo in equipos.items()}
        qr = {nombre: equipo.qr_token for nombre, equipo in equipos.items()}

    cabeceras = {nombre: await _cabeceras(client, f"hq-{marca}-{nombre}") for nombre in roles}
    yield _Datos(marca, equipo_ids, qr, ids, cabeceras)

    async with SessionLocal() as session:
        await session.execute(
            delete(Incidencia).where(Incidencia.equipo_id.in_(equipo_ids.values()))
        )
        await session.execute(delete(Equipo).where(Equipo.id.in_(equipo_ids.values())))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
        await session.commit()
    await engine.dispose()


async def _crear(
    datos: _Datos,
    estado: EstadoIncidencia,
    tecnico: str | None = "t1",
    *,
    equipo: str = "a",
    creada: datetime | None = None,
    resuelta: datetime | None = None,
) -> int:
    creada = creada or utcnow() - timedelta(days=10)
    async with SessionLocal() as session:
        fila = Incidencia(
            equipo_id=datos.equipos[equipo],
            reportada_por_id=datos.ids["alumno"],
            atendida_por_id=datos.ids[tecnico] if tecnico else None,
            tipo=TipoIncidencia.RED,
            titulo="Red",
            descripcion="Sin red",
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
                usuario_id=datos.ids["alumno"],
                creado_en=creada,
            )
        )
        if estado == RESUELTA:
            session.add(
                IncidenciaCambio(
                    incidencia_id=fila.id,
                    estado_anterior=EN_ATENCION,
                    estado_nuevo=RESUELTA,
                    usuario_id=datos.ids[tecnico] if tecnico else None,
                    creado_en=resuelta or creada + timedelta(hours=1),
                )
            )
        await session.commit()
        return fila.id


async def _lista(client, datos: _Datos, quien="t1", **params) -> list[dict]:
    response = await client.get(RUTA, headers=datos.cabeceras[quien], params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _historial(**extra) -> dict:
    return {"asignadas": "mias", "estado": "RESUELTA", "fechaDe": "resolucion", **extra}


def _iso(fecha: datetime) -> str:
    return fecha.isoformat(timespec="milliseconds") + "Z"


async def test_historial_solo_mis_resueltas_de_la_mas_reciente(client, datos: _Datos) -> None:
    # La base guarda milisegundos.
    ahora = utcnow().replace(microsecond=0)
    antigua = await _crear(datos, RESUELTA, resuelta=ahora - timedelta(days=2))
    # Se reportó después, pero se resolvió antes.
    reciente = await _crear(
        datos,
        RESUELTA,
        creada=ahora - timedelta(days=20),
        resuelta=ahora - timedelta(hours=1),
    )
    await _crear(datos, EN_ATENCION)
    await _crear(datos, RESUELTA, "t2")

    lista = await _lista(client, datos, **_historial())

    assert [r["id"] for r in lista] == [reciente, antigua]
    assert lista[0]["resueltaEn"] == _iso(ahora - timedelta(hours=1))
    assert lista[0]["solucion"] == "Cable cambiado"
    assert lista[0]["equipo"]["codigo"] == f"HQ-{datos.marca}-ALFA"
    assert lista[0]["folio"].startswith("INC-")


async def test_la_fecha_de_resolucion_coincide_con_el_historial(client, datos: _Datos) -> None:
    resuelta = await _crear(datos, RESUELTA)
    abierta = await _crear(datos, EN_ATENCION)

    detalle = (await client.get(f"{RUTA}/{resuelta}", headers=datos.cabeceras["t1"])).json()
    abierta_detalle = (await client.get(f"{RUTA}/{abierta}", headers=datos.cabeceras["t1"])).json()

    assert detalle["resueltaEn"] == detalle["historial"][-1]["fecha"]
    assert abierta_detalle["resueltaEn"] is None
    mios = await _lista(client, datos, asignadas="mias")
    assert {r["id"]: r["resueltaEn"] for r in mios}[abierta] is None


async def test_filtra_por_fecha_de_resolucion(client, datos: _Datos) -> None:
    corte = utcnow().replace(microsecond=0) - timedelta(days=1)
    # Reportada mucho antes del corte, resuelta justo en el corte: entra.
    en_corte = await _crear(datos, RESUELTA, creada=corte - timedelta(days=30), resuelta=corte)
    await _crear(datos, RESUELTA, resuelta=corte - timedelta(milliseconds=1))
    al_final = await _crear(datos, RESUELTA, resuelta=corte + timedelta(hours=2))

    dentro = await _lista(client, datos, **_historial(desde=_iso(corte)))
    acotado = await _lista(
        client,
        datos,
        **_historial(desde=_iso(corte), hasta=_iso(corte + timedelta(hours=2))),
    )
    # Por fecha de reporte (lo de antes) ninguna es del último día.
    por_reporte = await _lista(
        client, datos, asignadas="mias", estado="RESUELTA", desde=_iso(corte)
    )

    assert [r["id"] for r in dentro] == [al_final, en_corte]
    assert [r["id"] for r in acotado] == [en_corte]
    assert por_reporte == []


async def test_filtra_por_laboratorio(client, datos: _Datos) -> None:
    await _crear(datos, RESUELTA)
    del_b = await _crear(datos, RESUELTA, equipo="b")
    lista = await _lista(client, datos, **_historial(laboratorio=f"Lab {datos.marca} dos"))
    assert [r["id"] for r in lista] == [del_b]


async def test_busca_por_folio(client, datos: _Datos) -> None:
    buscada = await _crear(datos, RESUELTA)
    await _crear(datos, RESUELTA)
    anio = (utcnow() - timedelta(days=10)).year

    for texto in (
        f"INC-{anio}-{buscada:04d}",
        f"  inc-{anio}-{buscada:04d} ",
        f"{buscada:04d}",
        str(buscada),
        f"00{buscada}",
    ):
        lista = await _lista(client, datos, **_historial(q=texto))
        assert [r["id"] for r in lista] == [buscada], texto

    for texto in (f"INC-{anio - 1}-{buscada:04d}", "2147483648", "INC-20-1"):
        assert await _lista(client, datos, **_historial(q=texto)) == [], texto


async def test_busca_por_codigo_o_nombre_del_equipo(client, datos: _Datos) -> None:
    alfa = await _crear(datos, RESUELTA)
    beta = await _crear(datos, RESUELTA, equipo="b")

    async def ids(texto: str) -> list[int]:
        return sorted(r["id"] for r in await _lista(client, datos, **_historial(q=texto)))

    assert await ids("alfa") == [alfa]
    assert await ids(f"hq-{datos.marca}-BE") == [beta]
    assert await ids("equipo") == sorted([alfa, beta])
    # Los comodines se buscan como texto.
    assert await ids("100%_") == [beta]
    assert await ids("%") == [beta]
    assert await ids("_b") == [beta]
    assert await ids("gamma") == []
    assert await ids("   ") == sorted([alfa, beta])


@pytest.mark.parametrize("texto", ["x" * 101, "a\x00b"])
async def test_busqueda_invalida_responde_400(client, datos: _Datos, texto: str) -> None:
    response = await client.get(RUTA, headers=datos.cabeceras["t1"], params=_historial(q=texto))
    assert response.status_code == 400


@pytest.mark.parametrize(
    "params",
    [{"fechaDe": "otra"}, {"abiertas": "quizas"}],
)
async def test_parametros_invalidos_responden_400(client, datos: _Datos, params) -> None:
    response = await client.get(RUTA, headers=datos.cabeceras["t1"], params=params)
    assert response.status_code == 400


async def test_abiertas_excluye_las_resueltas(client, datos: _Datos) -> None:
    pendiente = await _crear(datos, PENDIENTE, None)
    en_atencion = await _crear(datos, EN_ATENCION)
    await _crear(datos, RESUELTA)

    mias = await _lista(client, datos, asignadas="mias", abiertas="true")
    del_equipo = await _lista(client, datos, equipoId=datos.equipos["a"], abiertas="true")
    todas = await _lista(client, datos, equipoId=datos.equipos["a"])

    assert [r["id"] for r in mias] == [en_atencion]
    assert [r["id"] for r in del_equipo] == [pendiente, en_atencion]
    assert len(todas) == 3


async def test_qr_muestra_el_equipo_y_sus_abiertas(client, datos: _Datos) -> None:
    ahora = utcnow()
    vieja = await _crear(datos, EN_ATENCION, "t2", creada=ahora - timedelta(days=3))
    pendiente = await _crear(datos, PENDIENTE, None, creada=ahora - timedelta(days=1))
    pendiente_vieja = await _crear(datos, PENDIENTE, None, creada=ahora - timedelta(days=2))
    await _crear(datos, RESUELTA)
    await _crear(datos, PENDIENTE, None, equipo="b")

    response = await client.get(f"{RUTA}/qr/{datos.qr['a']}", headers=datos.cabeceras["t1"])

    assert response.status_code == 200, response.text
    cuerpo = response.json()
    assert cuerpo["equipo"]["id"] == datos.equipos["a"]
    assert cuerpo["equipo"]["codigo"] == f"HQ-{datos.marca}-ALFA"
    assert cuerpo["equipo"]["laboratorio"] == f"Lab {datos.marca} uno"
    # Pendientes primero, de la más antigua; también las de otro técnico.
    assert [r["id"] for r in cuerpo["incidencias"]] == [pendiente_vieja, pendiente, vieja]
    assert cuerpo["incidencias"][2]["atendidaPor"]["fullName"] == "Persona t2"


async def test_qr_sin_incidencias_abiertas(client, datos: _Datos) -> None:
    await _crear(datos, RESUELTA, equipo="b")
    response = await client.get(f"{RUTA}/qr/{datos.qr['b']}", headers=datos.cabeceras["t2"])
    assert response.status_code == 200
    assert response.json()["incidencias"] == []


@pytest.mark.parametrize("token", ["no-existe", "x" * 129, " ", "baja"])
async def test_qr_invalido_responde_404(client, datos: _Datos, token: str) -> None:
    valor = datos.qr["baja"] if token == "baja" else token
    response = await client.get(f"{RUTA}/qr/{valor}", headers=datos.cabeceras["t1"])
    assert response.status_code == 404
    assert response.json()["message"] == "QR no válido o equipo inactivo"


async def test_qr_solo_para_soporte(client, datos: _Datos) -> None:
    ruta = f"{RUTA}/qr/{datos.qr['a']}"
    for quien in ("alumno", "admin"):
        assert (await client.get(ruta, headers=datos.cabeceras[quien])).status_code == 403
    assert (await client.get(ruta)).status_code == 401
