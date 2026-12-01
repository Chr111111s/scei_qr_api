from pathlib import Path
from uuid import uuid4

from anyio import to_thread

from app.core.config import settings
from app.domain.exceptions import BadRequestError, PayloadTooLargeError
from app.domain.ports.storage import StoragePort
from app.infrastructure.storage.images import normalizar_imagen

MAX_PHOTO_BYTES = 5 * 1024 * 1024
_PREFIJO = "/uploads/"


class LocalStorage(StoragePort):
    def __init__(self, upload_dir: Path | None = None) -> None:
        self.upload_dir = (upload_dir or settings.upload_path).resolve()

    async def save_incident_photo(self, data: bytes) -> str:
        if not data:
            raise BadRequestError("La imagen está vacía")
        if len(data) > MAX_PHOTO_BYTES:
            raise PayloadTooLargeError("La imagen supera el máximo de 5 MB")
        return await to_thread.run_sync(self._guardar, data)

    def _guardar(self, data: bytes) -> str:
        imagen = normalizar_imagen(data)
        carpeta = self.upload_dir / "incidencias"
        carpeta.mkdir(parents=True, exist_ok=True)
        # El nombre nunca depende de lo que envía el cliente.
        destino = carpeta / f"{uuid4()}.jpg"
        try:
            destino.write_bytes(imagen)
        except OSError:
            destino.unlink(missing_ok=True)
            raise
        return f"{_PREFIJO}incidencias/{destino.name}"

    async def delete_photo(self, url: str) -> None:
        ruta = self._ruta(url)
        if ruta is not None:
            await to_thread.run_sync(lambda: ruta.unlink(missing_ok=True))

    def photo_path(self, url: str) -> Path | None:
        ruta = self._ruta(url)
        return ruta if ruta is not None and ruta.is_file() else None

    def _ruta(self, url: str) -> Path | None:
        if not url.startswith(_PREFIJO):
            return None
        ruta = (self.upload_dir / url.removeprefix(_PREFIJO)).resolve()
        return ruta if ruta.is_relative_to(self.upload_dir) else None
