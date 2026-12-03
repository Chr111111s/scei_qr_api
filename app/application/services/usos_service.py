import logging

from app.domain.entities import Usage
from app.domain.enums import EstadoUso
from app.domain.exceptions import ConflictError, ForbiddenError, NotFoundError
from app.domain.ports.repositories import EquipmentRepository, UsageRepository

logger = logging.getLogger(__name__)


class UsosService:
    def __init__(self, usos: UsageRepository, equipos: EquipmentRepository) -> None:
        self.usos = usos
        self.equipos = equipos

    async def iniciar(
        self, qr_token: str, alumno_id: int, idempotency_key: str | None = None
    ) -> Usage:
        if idempotency_key is not None:
            existente = await self.usos.find_by_idempotency_key(alumno_id, idempotency_key)
            if existente is not None:
                return existente

        equipo = await self.equipos.find_by_qr_token(qr_token)
        if equipo is None or not equipo.activo:
            raise NotFoundError("QR no válido o equipo inactivo")

        uso_activo = await self.usos.find_active_by_alumno(alumno_id)
        if uso_activo is not None:
            if uso_activo.equipo_id == equipo.id:
                message = (
                    "Ya tiene un uso activo para este equipo. Finalícelo antes de iniciar otro."
                )
            else:
                codigo = uso_activo.equipo.codigo if uso_activo.equipo else uso_activo.equipo_id
                message = (
                    f'Ya tiene un uso activo del equipo "{codigo}". '
                    "Finalícelo antes de escanear otro QR."
                )
            raise ConflictError(message)

        uso_equipo = await self.usos.find_active_by_equipo(equipo.id)
        if uso_equipo is not None:
            raise ConflictError(
                f'El equipo "{equipo.codigo}" ya está en uso. '
                "Finaliza el uso actual antes de registrar otro."
            )

        uso = await self.usos.create(
            alumno_id=alumno_id,
            equipo_id=equipo.id,
            idempotency_key=idempotency_key,
        )
        logger.info(
            "uso_iniciado id=%s alumno_id=%s equipo_id=%s",
            uso.id,
            alumno_id,
            equipo.id,
        )
        return uso

    async def finalizar(self, usage_id: int, alumno_id: int) -> Usage:
        uso = await self.usos.find_by_id(usage_id)
        if uso is None:
            raise NotFoundError(f"Uso {usage_id} no encontrado")
        if uso.alumno_id != alumno_id:
            raise ForbiddenError("Solo puede finalizar sus propios usos")
        if uso.estado == EstadoUso.FINALIZADO:
            raise ConflictError("El uso ya fue finalizado")
        finalizado = await self.usos.finalize(usage_id)
        logger.info("uso_finalizado id=%s alumno_id=%s", usage_id, alumno_id)
        return finalizado

    async def mis_registros(self, alumno_id: int) -> list[Usage]:
        return await self.usos.list_by_alumno(alumno_id)

    async def historial(self, equipo_id: int, alumno_id: int | None) -> list[Usage]:
        return await self.usos.list_history(equipo_id=equipo_id, alumno_id=alumno_id)
