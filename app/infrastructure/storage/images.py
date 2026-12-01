import logging
from io import BytesIO

from PIL import Image, ImageOps

from app.domain.exceptions import BadRequestError

logger = logging.getLogger(__name__)

# MPO es el JPEG que generan algunas cámaras de teléfono.
_FORMATOS = {"JPEG", "MPO", "PNG", "WEBP"}
MAX_PIXELES = 25_000_000
_CALIDAD = 85


def normalizar_imagen(data: bytes) -> bytes:
    """Valida el contenido real y devuelve un JPEG sin metadatos (EXIF, GPS, comentarios)."""
    try:
        with Image.open(BytesIO(data), formats=["JPEG", "PNG", "WEBP"]) as original:
            if original.format not in _FORMATOS:
                raise BadRequestError("Formato de imagen no soportado (jpg, png, webp)")
            # Antes de decodificar: un archivo pequeño puede ocupar gigabytes en memoria.
            if original.width * original.height > MAX_PIXELES:
                raise BadRequestError("La imagen tiene demasiados píxeles")
            original.load()
            imagen = ImageOps.exif_transpose(original)
            if imagen.mode in ("RGBA", "LA", "PA") or "transparency" in imagen.info:
                transparente = imagen.convert("RGBA")
                imagen = Image.new("RGB", transparente.size, "white")
                imagen.paste(transparente, mask=transparente.getchannel("A"))
            else:
                imagen = imagen.convert("RGB")
            imagen.info = {}
            salida = BytesIO()
            imagen.save(salida, format="JPEG", quality=_CALIDAD)
            return salida.getvalue()
    except BadRequestError:
        raise
    except Exception as exc:
        # Pillow lanza errores muy distintos según cómo esté dañado el archivo.
        logger.info("Imagen rechazada: %s", type(exc).__name__)
        raise BadRequestError("La imagen no es válida. Usa jpg, png o webp") from exc
