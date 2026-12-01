"""HU-AL-08: foto del reporte: validación, almacenamiento y acceso."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from time import time_ns

import pytest
from PIL import Image
from pydantic import ValidationError
from sqlalchemy import delete, func, select

from app.api.deps import get_incidencias_service, get_storage
from app.application.services.incidencias_service import IncidenciasService
from app.core.config import Settings
from app.core.security import hash_password
from app.domain.entities import Incident
from app.domain.enums import Rol
from app.infrastructure.db.models import Equipo, Incidencia, Usuario
from app.infrastructure.db.repositories import (
    SqlAlchemyEquipmentRepository,
    SqlAlchemyIncidentRepository,
)
from app.infrastructure.db.session import SessionLocal, engine
from app.infrastructure.storage import images
from app.infrastructure.storage.local import MAX_PHOTO_BYTES, LocalStorage
from app.main import app

RUTA = "/api/v1/incidencias"
CLAVE = "Password123!"


def _imagen(formato: str, *, tamano: tuple[int, int] = (40, 20), modo: str = "RGB", **extra):
    salida = BytesIO()
    Image.new(modo, tamano, "red").save(salida, format=formato, **extra)
    return salida.getvalue()


@dataclass
class _Datos:
    equipo: int
    cabeceras: list[dict[str, str]]


@pytest.fixture
def carpeta(tmp_path: Path) -> Iterator[Path]:
    """Las fotos de prueba nunca tocan la carpeta real."""
    app.dependency_overrides[get_storage] = lambda: LocalStorage(tmp_path)
    yield tmp_path
    app.dependency_overrides.clear()


async def _cabeceras(client, username: str) -> dict[str, str]:
    response = await client.post(
        "/api/v1/auth/login", json={"username": username, "password": CLAVE}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['accessToken']}"}


@pytest.fixture
async def datos(client, carpeta: Path) -> AsyncIterator[_Datos]:
    await engine.dispose()
    marca = time_ns()
    async with SessionLocal() as session:
        alumnos = [
            Usuario(
                username=f"foto-{marca}-{i}",
                password_hash=hash_password(CLAVE),
                full_name=f"Alumno fotos {i}",
                rol=Rol.ALUMNO,
                activo=True,
            )
            for i in range(2)
        ]
        equipo = Equipo(
            codigo=f"FOTO-{marca}",
            nombre="Equipo fotos",
            ubicacion="Fila A",
            qr_token=f"foto-{marca}",
        )
        session.add_all([*alumnos, equipo])
        await session.commit()
        ids = [alumno.id for alumno in alumnos]
        nombres = [alumno.username for alumno in alumnos]
        equipo_id = equipo.id

    yield _Datos(equipo_id, [await _cabeceras(client, nombre) for nombre in nombres])

    async with SessionLocal() as session:
        await session.execute(delete(Incidencia).where(Incidencia.equipo_id == equipo_id))
        await session.execute(delete(Equipo).where(Equipo.id == equipo_id))
        await session.execute(delete(Usuario).where(Usuario.id.in_(ids)))
        await session.commit()
    await engine.dispose()


async def _reportar(
    client,
    datos: _Datos,
    foto: bytes | None,
    *,
    nombre: str = "foto.jpg",
    mime: str = "image/jpeg",
    **campos: str,
):
    cuerpo = {"equipoId": str(datos.equipo), "tipo": "HARDWARE", "descripcion": "Falla"}
    return await client.post(
        RUTA,
        headers=datos.cabeceras[0],
        data={**cuerpo, **campos},
        files=None if foto is None else {"foto": (nombre, foto, mime)},
    )


def _archivos(carpeta: Path) -> list[Path]:
    return [ruta for ruta in carpeta.rglob("*") if ruta.is_file()]


async def _guardadas(datos: _Datos) -> int:
    async with SessionLocal() as session:
        stmt = (
            select(func.count())
            .select_from(Incidencia)
            .where(Incidencia.equipo_id == datos.equipo)
        )
        return await session.scalar(stmt) or 0


async def _ver(client, reporte: dict, cabeceras: dict[str, str] | None = None):
    return await client.get(f"{RUTA}/{reporte['id']}/foto", headers=cabeceras)


@pytest.mark.parametrize(
    ("formato", "modo"),
    [("JPEG", "RGB"), ("JPEG", "L"), ("JPEG", "CMYK"), ("PNG", "RGB"), ("PNG", "RGBA"),
     ("PNG", "P"), ("PNG", "LA"), ("WEBP", "RGB"), ("WEBP", "RGBA")],
)
async def test_guarda_formatos_permitidos_como_jpeg(
    client, datos: _Datos, carpeta: Path, formato: str, modo: str
) -> None:
    relleno = {"RGBA": (255, 0, 0, 0), "LA": (9, 0)}.get(modo, 0)
    origen = BytesIO()
    Image.new(modo, (40, 20), relleno).save(origen, format=formato)

    # El tipo y la extensión declarados no importan: cuenta el contenido.
    response = await _reportar(client, datos, origen.getvalue(), nombre="x.bin", mime="text/plain")

    assert response.status_code == 200, response.text
    reporte = response.json()
    assert reporte["fotoUrl"] == f"/api/v1/incidencias/{reporte['id']}/foto"
    foto = await client.get(reporte["fotoUrl"], headers=datos.cabeceras[0])
    assert foto.status_code == 200
    assert foto.headers["content-type"] == "image/jpeg"
    assert foto.headers["x-content-type-options"] == "nosniff"
    assert "no-store" in foto.headers["cache-control"]
    with Image.open(BytesIO(foto.content)) as imagen:
        assert (imagen.format, imagen.size) == ("JPEG", (40, 20))
        if modo in ("RGBA", "LA"):
            assert all(canal > 250 for canal in imagen.convert("RGB").getpixel((5, 5)))
    assert len(_archivos(carpeta)) == 1


@pytest.mark.parametrize(
    "foto",
    [
        pytest.param(b"", id="vacia"),
        pytest.param(b"esto no es una imagen", id="texto"),
        pytest.param(b"<svg xmlns='http://www.w3.org/2000/svg'/>", id="svg"),
        pytest.param(_imagen("GIF"), id="gif"),
        pytest.param(_imagen("BMP"), id="bmp"),
        pytest.param(b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00mif1heic" + b"\x00" * 64, id="heic"),
        pytest.param(_imagen("JPEG", tamano=(400, 400))[:-200], id="jpeg truncado"),
        pytest.param(_imagen("PNG", tamano=(400, 400))[:60], id="png truncado"),
        pytest.param(b"\xff\xd8\xff\xe0", id="solo la firma"),
    ],
)
async def test_contenido_invalido_responde_400_y_no_guarda_nada(
    client, datos: _Datos, carpeta: Path, foto: bytes
) -> None:
    response = await _reportar(client, datos, foto, nombre="foto.png", mime="image/png")

    assert response.status_code == 400, response.text
    assert _archivos(carpeta) == []
    assert await _guardadas(datos) == 0


@pytest.mark.parametrize(("extra", "estado"), [(0, 200), (1, 413)])
async def test_limite_de_5_mb(
    client, datos: _Datos, carpeta: Path, extra: int, estado: int
) -> None:
    base = _imagen("JPEG")
    foto = base + b"\x00" * (MAX_PHOTO_BYTES + extra - len(base))

    response = await _reportar(client, datos, foto)

    assert response.status_code == estado, response.text
    assert len(_archivos(carpeta)) == (1 if estado == 200 else 0)
    assert await _guardadas(datos) == (1 if estado == 200 else 0)


async def test_dimensiones_enormes_se_rechazan_sin_decodificar(
    client, datos: _Datos, carpeta: Path, monkeypatch
) -> None:
    foto = _imagen("PNG", tamano=(6000, 6000), modo="1")
    assert len(foto) < 100_000

    def no_decodificar(*_args, **_kwargs):
        raise AssertionError("se decodificó la imagen")

    monkeypatch.setattr("PIL.PngImagePlugin.PngImageFile.load", no_decodificar)
    response = await _reportar(client, datos, foto, mime="image/png")

    assert response.status_code == 400
    assert response.json()["message"] == "La imagen tiene demasiados píxeles"
    assert _archivos(carpeta) == []


async def test_el_limite_de_pixeles_es_inclusivo(client, datos, carpeta, monkeypatch) -> None:
    monkeypatch.setattr(images, "MAX_PIXELES", 800)

    assert (await _reportar(client, datos, _imagen("PNG", tamano=(40, 20)))).status_code == 200
    assert (await _reportar(client, datos, _imagen("PNG", tamano=(40, 21)))).status_code == 400


async def test_elimina_gps_y_comentarios_y_aplica_la_orientacion(
    client, datos: _Datos, carpeta: Path
) -> None:
    exif = Image.Exif()
    exif[0x0112] = 6  # girar 90°
    exif[0x010F] = "MARCA-SECRETA"
    exif.get_ifd(0x8825)[1] = "N"
    exif.get_ifd(0x8825)[2] = (18.0, 51.0, 0.0)
    foto = _imagen("JPEG", tamano=(40, 20), exif=exif, comment=b"COMENTARIO-SECRETO")
    assert b"MARCA-SECRETA" in foto and b"COMENTARIO-SECRETO" in foto

    assert (await _reportar(client, datos, foto)).status_code == 200

    guardada = _archivos(carpeta)[0].read_bytes()
    assert b"SECRET" not in guardada and b"Exif" not in guardada
    with Image.open(BytesIO(guardada)) as imagen:
        assert imagen.size == (20, 40)
        assert not imagen.getexif()


async def test_elimina_el_texto_de_un_png(client, datos: _Datos, carpeta: Path) -> None:
    from PIL.PngImagePlugin import PngInfo

    info = PngInfo()
    info.add_text("Location", "COORDENADA-SECRETA")
    foto = _imagen("PNG", pnginfo=info)

    assert (await _reportar(client, datos, foto)).status_code == 200
    assert b"SECRETA" not in _archivos(carpeta)[0].read_bytes()


@pytest.mark.parametrize("nombre", ["../../fuera.png", "..\\..\\fuera.png", "/etc/x.html", "a.php"])
async def test_el_nombre_del_cliente_no_se_usa(
    client, datos: _Datos, carpeta: Path, nombre: str
) -> None:
    assert (await _reportar(client, datos, _imagen("PNG"), nombre=nombre)).status_code == 200

    [archivo] = _archivos(carpeta)
    assert archivo.parent == carpeta / "incidencias"
    assert archivo.suffix == ".jpg" and "fuera" not in archivo.name
    assert list(carpeta.parent.glob("fuera*")) == []


@pytest.mark.parametrize("url", ["/uploads/../secreto.txt", "/etc/passwd", "secreto.txt", ""])
def test_no_lee_ni_borra_fuera_de_la_carpeta(tmp_path: Path, url: str) -> None:
    (tmp_path / "secreto.txt").write_text("x")
    almacen = LocalStorage(tmp_path / "fotos")

    assert almacen.photo_path(url) is None
    asyncio.run(almacen.delete_photo(url))
    assert (tmp_path / "secreto.txt").exists()


async def test_solo_dueno_soporte_y_admin_ven_la_foto(client, datos: _Datos) -> None:
    reporte = (await _reportar(client, datos, _imagen("JPEG"))).json()

    assert (await _ver(client, reporte, datos.cabeceras[0])).status_code == 200
    for username in ("soporte", "admin"):
        cabeceras = await _cabeceras(client, username)
        assert (await _ver(client, reporte, cabeceras)).status_code == 200
    assert (await _ver(client, reporte, datos.cabeceras[1])).status_code == 403
    assert (await _ver(client, reporte)).status_code == 401


async def test_la_url_publica_anterior_ya_no_existe(client, datos: _Datos, carpeta: Path) -> None:
    await _reportar(client, datos, _imagen("JPEG"))
    [archivo] = _archivos(carpeta)

    response = await client.get(f"/uploads/incidencias/{archivo.name}")

    assert response.status_code == 404


async def test_sin_foto_inexistente_o_perdida_responde_404(
    client, datos: _Datos, carpeta: Path
) -> None:
    sin_foto = (await _reportar(client, datos, None)).json()
    assert sin_foto["fotoUrl"] is None
    con_foto = (await _reportar(client, datos, _imagen("JPEG"))).json()
    _archivos(carpeta)[0].unlink()

    for reporte in (sin_foto, con_foto, {"id": 2_147_483_647}):
        assert (await _ver(client, reporte, datos.cabeceras[0])).status_code == 404
    assert (await _ver(client, {"id": 2_147_483_648}, datos.cabeceras[0])).status_code == 400


async def test_una_foto_anterior_se_sigue_viendo(client, datos: _Datos, carpeta: Path) -> None:
    reporte = (await _reportar(client, datos, None)).json()
    (carpeta / "incidencias").mkdir(exist_ok=True)
    (carpeta / "incidencias" / "vieja.png").write_bytes(_imagen("PNG"))
    async with SessionLocal() as session:
        fila = await session.get(Incidencia, reporte["id"])
        assert fila is not None
        fila.foto_url = "/uploads/incidencias/vieja.png"
        await session.commit()

    foto = await _ver(client, reporte, datos.cabeceras[0])

    assert foto.status_code == 200
    assert foto.headers["content-type"] == "image/png"


async def test_un_reintento_no_duplica_la_foto(client, datos: _Datos, carpeta: Path) -> None:
    respuestas = [
        await _reportar(client, datos, _imagen("JPEG"), idempotencyKey="foto-1") for _ in range(2)
    ]

    assert len({r.json()["folio"] for r in respuestas}) == 1
    assert len(_archivos(carpeta)) == 1


class _EnBarrera(SqlAlchemyIncidentRepository):
    barrera: asyncio.Barrier

    async def create(self, **kwargs) -> Incident:
        await self.barrera.wait()
        return await super().create(**kwargs)


async def test_reintentos_simultaneos_dejan_una_sola_foto(
    client, datos: _Datos, carpeta: Path
) -> None:
    barrera = asyncio.Barrier(4)

    async def servicio() -> AsyncIterator[IncidenciasService]:
        async with SessionLocal() as session:
            repo = _EnBarrera(session)
            repo.barrera = barrera
            yield IncidenciasService(
                repo, SqlAlchemyEquipmentRepository(session), LocalStorage(carpeta)
            )

    app.dependency_overrides[get_incidencias_service] = servicio
    respuestas = await asyncio.wait_for(
        asyncio.gather(
            *(_reportar(client, datos, _imagen("JPEG"), idempotencyKey="a") for _ in range(4))
        ),
        timeout=15,
    )
    del app.dependency_overrides[get_incidencias_service]

    assert {r.status_code for r in respuestas} == {200}
    assert len({r.json()["folio"] for r in respuestas}) == 1
    assert len(_archivos(carpeta)) == 1
    foto = await _ver(client, respuestas[0].json(), datos.cabeceras[0])
    assert foto.status_code == 200


async def test_si_no_se_guarda_el_reporte_no_queda_la_foto(
    client, datos: _Datos, carpeta: Path, monkeypatch
) -> None:
    async def falla(self, **_kwargs):
        assert len(_archivos(carpeta)) == 1
        raise RuntimeError("base caída")

    monkeypatch.setattr(SqlAlchemyIncidentRepository, "create", falla)
    with pytest.raises(RuntimeError, match="base caída"):
        await _reportar(client, datos, _imagen("JPEG"))

    assert _archivos(carpeta) == []


async def test_un_reporte_rechazado_no_guarda_la_foto(
    client, datos: _Datos, carpeta: Path
) -> None:
    for campos in ({"descripcion": "  "}, {"tipo": "X"}, {"equipoId": "2147483647"}):
        response = await _reportar(client, datos, _imagen("JPEG"), **campos)
        assert response.status_code in (400, 404)

    assert _archivos(carpeta) == []


def test_un_driver_no_soportado_impide_arrancar() -> None:
    with pytest.raises(ValidationError, match="STORAGE_DRIVER"):
        Settings(storage_driver="s3")
    assert Settings(storage_driver=" LOCAL ").storage_driver == "local"
