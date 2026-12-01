"""HU-ST-01 y HU-ST-02: sesión de cuentas activas, orden y filtros del listado de soporte."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime, timedelta
from time import time_ns

import pytest
from sqlalchemy import delete

from app.core.security import hash_password
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.infrastructure.db.models import Equipo, Incidencia, Usuario
from app.infrastructure.db.session import SessionLocal, engine

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"
PENDIENTE, EN_ATENCION, RESUELTA = EstadoIncidencia
# Fecha lejana: los filtros de las pruebas no se mezclan con otros datos.
BASE = datetime(2031, 5, 10, 12, 0)


@dataclass
class _Datos:
    marca: int
    usuarios: dict[str, int]
    cabeceras: dict[str, dict[str, str]]
    equipos: dict[str, int]
    laboratorios: dict[str, str]


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


@pytest.fixture
async def datos(client) -> AsyncIterator[_Datos]:
    # Cada prueba usa su propio event loop: no se reutilizan conexiones del anterior.
    await engine.dispose()
    marca = time_ns()
    roles = {"alumno": Rol.ALUMNO, "soporte": Rol.SOPORTE, "admin": Rol.ADMIN}
    laboratorios = {"a": f"Laboratorio Cómputo Ñ {marca}", "b": f"Laboratorio B {marca}"}
    async with SessionLocal() as session:
        usuarios = {
            nombre: Usuario(
                username=f"ls-{marca}-{nombre}",
                password_hash=hash_password(CLAVE),
                full_name=f"Persona {nombre}",
                rol=rol,
                activo=True,
            )
            for nombre, rol in roles.items()
        }
        equipos = {
            clave: Equipo(
                codigo=f"LS-{marca}-{clave}",
                nombre="Equipo",
                ubicacion="Fila A",
                laboratorio=laboratorio,
                qr_token=f"ls-{marca}-{clave}",
            )
            for clave, laboratorio in {**laboratorios, "sin": None, "blanco": "  "}.items()
        }
        session.add_all([*usuarios.values(), *equipos.values()])
        await session.commit()
        ids = {nombre: usuario.id for nombre, usuario in usuarios.items()}
        equipo_ids = {clave: equipo.id for clave, equipo in equipos.items()}

    yield _Datos(
        marca,
        ids,
        {nombre: await _cabeceras(client, f"ls-{marca}-{nombre}") for nombre in roles},
        equipo_ids,
        laboratorios,
    )

    async with SessionLocal() as session:
        await session.execute(
            delete(Incidencia).where(Incidencia.equipo_id.in_(equipo_ids.values()))
        )
        await session.execute(delete(Equipo).where(Equipo.id.in_(equipo_ids.values())))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids.values())))
        await session.commit()
    await engine.dispose()


async def _crear(datos: _Datos, *filas: tuple[str, EstadoIncidencia, datetime]) -> list[int]:
    """Guarda las incidencias en ese orden y devuelve sus ids."""
    async with SessionLocal() as session:
        ids = []
        for equipo, estado, creada in filas:
            fila = Incidencia(
                equipo_id=datos.equipos[equipo],
                reportada_por_id=datos.usuarios["alumno"],
                tipo=TipoIncidencia.RED,
                titulo="Red",
                descripcion="Sin red",
                estado=estado,
                creada_en=creada,
            )
            session.add(fila)
            await session.flush()
            ids.append(fila.id)
        await session.commit()
    return ids


async def _lista(client, datos: _Datos, quien: str = "soporte", **params) -> list[int]:
    response = await client.get(RUTA, headers=datos.cabeceras[quien], params=params)
    assert response.status_code == 200, response.text
    propios = set(datos.equipos.values())
    return [r["id"] for r in response.json() if r["equipoId"] in propios]


async def test_pendientes_primero_y_de_la_mas_antigua(client, datos: _Datos) -> None:
    horas = timedelta(hours=1)
    # Ni los ids ni las fechas siguen el orden esperado.
    r1, p2, a1, p1, r2, a2, p3 = await _crear(
        datos,
        ("a", RESUELTA, BASE + 9 * horas),
        ("a", PENDIENTE, BASE + 5 * horas),
        ("a", EN_ATENCION, BASE + 1 * horas),
        ("a", PENDIENTE, BASE + 3 * horas),
        ("a", RESUELTA, BASE + 2 * horas),
        ("a", EN_ATENCION, BASE + 8 * horas),
        ("a", PENDIENTE, BASE + 5 * horas),
    )

    esperado = [p1, p2, p3, a1, a2, r1, r2]
    assert await _lista(client, datos) == esperado
    assert await _lista(client, datos, quien="admin") == esperado


async def test_cada_filtro_y_su_combinacion(client, datos: _Datos) -> None:
    dia = timedelta(days=1)
    a0, b0, a1, b1, sin1 = await _crear(
        datos,
        ("a", PENDIENTE, BASE),
        ("b", PENDIENTE, BASE),
        ("a", EN_ATENCION, BASE + dia),
        ("b", PENDIENTE, BASE + dia),
        ("sin", PENDIENTE, BASE + dia),
    )
    lab_a, lab_b = datos.laboratorios["a"], datos.laboratorios["b"]
    manana = (BASE + dia).isoformat() + "Z"

    assert await _lista(client, datos, estado="EN_ATENCION") == [a1]
    assert await _lista(client, datos, laboratorio=lab_a) == [a0, a1]
    assert await _lista(client, datos, laboratorio=f"  {lab_b} ") == [b0, b1]
    assert await _lista(client, datos, desde=manana) == [b1, sin1, a1]
    assert await _lista(client, datos, hasta=manana) == [a0, b0]
    assert await _lista(client, datos, equipoId=str(datos.equipos["b"])) == [b0, b1]
    assert await _lista(
        client, datos, estado="PENDIENTE", laboratorio=lab_b, desde=manana
    ) == [b1]
    assert await _lista(client, datos, estado="RESUELTA", laboratorio=lab_b) == []
    # Vacío es no filtrar; parcial o inexistente no coincide.
    assert len(await _lista(client, datos, laboratorio=" ")) == 5
    assert await _lista(client, datos, laboratorio=lab_a[:-1]) == []


async def test_los_limites_son_el_dia_local_de_quien_consulta(client, datos: _Datos) -> None:
    # 10 de mayo en UTC-6: del 10 a las 06:00Z al 11 a las 06:00Z.
    inicio = datetime(2031, 5, 10, 6, 0)
    antes, primera, ultima, despues = await _crear(
        datos,
        ("a", PENDIENTE, inicio - timedelta(milliseconds=1)),
        ("a", PENDIENTE, inicio),
        ("a", PENDIENTE, inicio + timedelta(days=1, milliseconds=-1)),
        ("a", PENDIENTE, inicio + timedelta(days=1)),
    )

    con_zona = {"desde": "2031-05-10T00:00:00-06:00", "hasta": "2031-05-11T00:00:00-06:00"}
    en_utc = {"desde": "2031-05-10T06:00:00.000Z", "hasta": "2031-05-11T06:00:00.000Z"}
    sin_zona = {"desde": "2031-05-10T06:00:00", "hasta": "2031-05-11T06:00:00"}
    for limites in (con_zona, en_utc, sin_zona):
        assert await _lista(client, datos, **limites) == [primera, ultima]
    assert await _lista(client, datos, desde=en_utc["desde"]) == [primera, ultima, despues]
    assert await _lista(client, datos, hasta=en_utc["hasta"]) == [antes, primera, ultima]


@pytest.mark.parametrize(
    "params",
    [
        {"desde": "2031-05-11T00:00:00Z", "hasta": "2031-05-10T00:00:00Z"},
        {"desde": "2031-05-10T00:00:00Z", "hasta": "2031-05-10T00:00:00Z"},
        {"desde": "2031-05-10T12:00:00-06:00", "hasta": "2031-05-10T17:00:00Z"},
        {"desde": "ayer"},
        {"hasta": "2031-13-01T00:00:00Z"},
        {"desde": "0001-01-01T00:00:00+14:00"},
        {"hasta": "9999-12-31T23:59:59-14:00"},
        {"estado": "CANCELADA"},
        {"laboratorio": "x" * 201},
        {"laboratorio": "a\x00b"},
    ],
)
async def test_parametros_invalidos_responden_400(client, datos: _Datos, params: dict) -> None:
    response = await client.get(RUTA, headers=datos.cabeceras["soporte"], params=params)
    assert response.status_code == 400, response.text


async def test_laboratorios_sin_repetir_ni_vacios(client, datos: _Datos) -> None:
    for quien in ("soporte", "admin"):
        response = await client.get(f"{RUTA}/laboratorios", headers=datos.cabeceras[quien])
        assert response.status_code == 200
        nombres = response.json()
        assert all(nombre.strip() for nombre in nombres)
        assert len(nombres) == len(set(nombres))
        assert {*datos.laboratorios.values()} <= set(nombres)


async def test_alumno_y_sin_sesion_no_acceden(client, datos: _Datos) -> None:
    for ruta in (RUTA, f"{RUTA}/laboratorios"):
        assert (await client.get(ruta)).status_code == 401
        response = await client.get(ruta, headers=datos.cabeceras["alumno"])
        assert response.status_code == 403


async def test_el_listado_incluye_lo_que_muestra_soporte(client, datos: _Datos) -> None:
    [id_] = await _crear(datos, ("a", PENDIENTE, BASE))
    response = await client.get(
        RUTA,
        headers=datos.cabeceras["soporte"],
        params={"laboratorio": datos.laboratorios["a"]},
    )
    [fila] = response.json()
    assert fila["folio"] == f"INC-2031-{id_:04d}"
    assert fila["tipo"] == "RED"
    assert fila["creadaEn"] == "2031-05-10T12:00:00.000Z"
    assert fila["equipo"]["laboratorio"] == datos.laboratorios["a"]
    assert fila["equipo"]["ubicacion"] == "Fila A"
    assert fila["reportadaPor"]["fullName"] == "Persona alumno"


async def _actualizar(usuario_id: int, **valores) -> None:
    async with SessionLocal() as session:
        usuario = await session.get(Usuario, usuario_id)
        assert usuario is not None
        for campo, valor in valores.items():
            setattr(usuario, campo, valor)
        await session.commit()


@pytest.mark.parametrize(
    ("quien", "ruta"),
    [
        ("soporte", RUTA),
        ("alumno", f"{RUTA}/mis-reportes"),
        ("alumno", "/api/v1/usos/mis-registros"),
        ("admin", "/api/v1/usuarios"),
    ],
)
async def test_una_cuenta_desactivada_pierde_la_sesion_abierta(
    client, datos: _Datos, quien: str, ruta: str
) -> None:
    async def estado() -> int:
        return (await client.get(ruta, headers=datos.cabeceras[quien])).status_code

    assert await estado() == 200
    await _actualizar(datos.usuarios[quien], activo=False)
    assert await estado() == 401
    login = await client.post(
        "/api/v1/auth/login",
        json={"username": f"ls-{datos.marca}-{quien}", "password": CLAVE},
    )
    assert login.status_code == 401
    await _actualizar(datos.usuarios[quien], activo=True)
    assert await estado() == 200


async def test_una_cuenta_desactivada_no_puede_cambiar_incidencias(client, datos: _Datos) -> None:
    [id_] = await _crear(datos, ("a", PENDIENTE, BASE))
    await _actualizar(datos.usuarios["soporte"], activo=False)

    response = await client.patch(f"{RUTA}/{id_}/tomar", headers=datos.cabeceras["soporte"])

    assert response.status_code == 401
    async with SessionLocal() as session:
        fila = await session.get(Incidencia, id_)
        assert fila is not None and fila.estado == PENDIENTE


async def test_el_rol_vigente_es_el_de_la_cuenta(client, datos: _Datos) -> None:
    await _actualizar(datos.usuarios["soporte"], rol=Rol.ALUMNO)
    response = await client.get(RUTA, headers=datos.cabeceras["soporte"])
    assert response.status_code == 403


async def test_una_cuenta_eliminada_pierde_la_sesion(client, datos: _Datos) -> None:
    async with SessionLocal() as session:
        await session.execute(delete(Usuario).where(Usuario.id == datos.usuarios["soporte"]))
        await session.commit()
    response = await client.get(RUTA, headers=datos.cabeceras["soporte"])
    assert response.status_code == 401
