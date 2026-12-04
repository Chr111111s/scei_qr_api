import logging
from typing import Any
from uuid import uuid4

from app.domain.entities import Equipment
from app.domain.exceptions import ConflictError, NotFoundError
from app.domain.ports.exports import QrLabelExporterPort
from app.domain.ports.push import AvisosUsosPort
from app.domain.ports.repositories import EquipmentRepository
from app.domain.ports.storage import QrGeneratorPort

logger = logging.getLogger(__name__)


class EquiposService:
    def __init__(
        self,
        equipos: EquipmentRepository,
        qr_generator: QrGeneratorPort,
        label_exporter: QrLabelExporterPort,
        avisos_usos: AvisosUsosPort | None = None,
    ) -> None:
        self.equipos = equipos
        self.qr_generator = qr_generator
        self.label_exporter = label_exporter
        self.avisos_usos = avisos_usos

    async def find_all(
        self,
        *,
        activo: bool | None,
        q: str | None,
        ubicacion: str | None,
        laboratorio: str | None = None,
    ) -> list[Equipment]:
        return await self.equipos.find_all(
            activo=activo,
            q=q,
            ubicacion=ubicacion,
            laboratorio=laboratorio,
        )

    async def find_one(self, equipment_id: int) -> Equipment:
        equipo = await self.equipos.find_by_id(equipment_id)
        if equipo is None:
            raise NotFoundError(f"Equipo {equipment_id} no encontrado")
        return equipo

    async def create(
        self,
        *,
        codigo: str,
        nombre: str,
        descripcion: str | None,
        ubicacion: str,
        laboratorio: str | None = None,
    ) -> Equipment:
        if await self.equipos.find_by_code(codigo) is not None:
            raise ConflictError(f'El código "{codigo}" ya está registrado')
        return await self.equipos.create(
            codigo=codigo,
            nombre=nombre,
            descripcion=descripcion,
            ubicacion=ubicacion,
            laboratorio=(laboratorio or "").strip() or None,
            qr_token=str(uuid4()),
        )

    async def update(
        self, equipment_id: int, values: dict[str, Any], *, autor_id: int | None = None
    ) -> Equipment:
        actual = await self.find_one(equipment_id)
        codigo = values.get("codigo")
        if codigo is not None:
            existing = await self.equipos.find_by_code(codigo)
            if existing is not None and existing.id != equipment_id:
                raise ConflictError(f'El código "{codigo}" ya está registrado')
        if not (actual.activo and values.get("activo") is False):
            return await self.equipos.update(equipment_id, values)
        # HU-AL-04: un equipo dado de baja no puede seguir en uso.
        equipo, uso = await self.equipos.update_cerrando_uso(
            equipment_id, values, autor_id=autor_id
        )
        if uso is not None and self.avisos_usos is not None:
            try:
                await self.avisos_usos.uso_cerrado(uso, "El equipo fue dado de baja.")
            except Exception:
                logger.exception("No se pudo avisar el cierre del uso %s", uso.id)
        return equipo

    async def get_qr_document(self, equipment_id: int, format: str) -> tuple[bytes, str, str]:
        """Devuelve (contenido, content-type, nombre de archivo).

        HU-AD-07: además del PNG/SVG, genera un PDF de etiqueta con el QR y el
        identificador legible del equipo.
        """
        equipo = await self.find_one(equipment_id)
        if format == "svg":
            return (
                self.qr_generator.svg(equipo.qr_token),
                "image/svg+xml",
                f"{equipo.codigo}-qr.svg",
            )
        if format == "pdf":
            return (
                self.label_exporter.single_label(equipo),
                "application/pdf",
                f"etiqueta-{equipo.codigo}.pdf",
            )
        return (
            self.qr_generator.png(equipo.qr_token),
            "image/png",
            f"{equipo.codigo}-qr.png",
        )

    async def get_labels_sheet(
        self,
        *,
        laboratorio: str | None,
        ubicacion: str | None,
        activo: bool | None,
    ) -> tuple[bytes, str]:
        """HU-AD-07: etiquetas por lote (p. ej. todo un laboratorio)."""
        equipos = await self.find_all(
            activo=activo,
            q=None,
            ubicacion=ubicacion,
            laboratorio=laboratorio,
        )
        if not equipos:
            raise NotFoundError("No hay equipos que coincidan con el lote solicitado")
        nombre = (laboratorio or ubicacion or "equipos").strip()
        return self.label_exporter.labels_sheet(equipos), nombre

    async def resolve_qr_token(self, qr_token: str) -> Equipment:
        equipo = await self.equipos.find_by_qr_token(qr_token)
        if equipo is None or not equipo.activo:
            raise NotFoundError("QR no válido o equipo inactivo")
        return equipo

    async def regenerate_qr(self, equipment_id: int) -> Equipment:
        await self.find_one(equipment_id)
        return await self.equipos.update_qr_token(equipment_id, str(uuid4()))
