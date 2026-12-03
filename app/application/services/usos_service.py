from datetime import UTC, datetime

from app.domain.entities import Equipment, Usage
from app.domain.enums import EstadoUso
from app.domain.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.domain.ports.repositories import EquipmentRepository, UsageRepository

MAX_BUSQUEDA = 100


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

        conflicto = await self._conflicto(equipo, alumno_id)
        if conflicto is None:
            try:
                return await self.usos.create(
                    alumno_id=alumno_id,
                    equipo_id=equipo.id,
                    idempotency_key=idempotency_key,
                )
            except ConflictError as exc:
                # Otra petición simultánea se registró primero.
                conflicto = await self._conflicto(equipo, alumno_id) or exc

        # El conflicto puede ser este mismo registro, recién guardado por un reintento simultáneo.
        if idempotency_key is not None:
            existente = await self.usos.find_by_idempotency_key(alumno_id, idempotency_key)
            if existente is not None:
                return existente
        raise conflicto

    async def _conflicto(self, equipo: Equipment, alumno_id: int) -> ConflictError | None:
        uso_activo = await self.usos.find_active_by_alumno(alumno_id)
        if uso_activo is not None:
            if uso_activo.equipo_id == equipo.id:
                return ConflictError(
                    "Ya tiene un uso activo para este equipo. Finalícelo antes de iniciar otro."
                )
            codigo = uso_activo.equipo.codigo if uso_activo.equipo else uso_activo.equipo_id
            return ConflictError(
                f'Ya tiene un uso activo del equipo "{codigo}". '
                "Finalícelo antes de escanear otro QR."
            )

        uso_equipo = await self.usos.find_active_by_equipo(equipo.id)
        if uso_equipo is not None:
            return ConflictError(
                f'El equipo "{equipo.codigo}" ya está en uso. '
                "Finaliza el uso actual antes de registrar otro."
            )
        return None

    async def finalizar(self, usage_id: int, alumno_id: int) -> Usage:
        uso = await self.usos.find_by_id(usage_id)
        if uso is None:
            raise NotFoundError(f"Uso {usage_id} no encontrado")
        if uso.alumno_id != alumno_id:
            raise ForbiddenError("Solo puede finalizar sus propios usos")
        if uso.estado == EstadoUso.FINALIZADO:
            raise ConflictError("El uso ya fue finalizado")
        return await self.usos.finalize(usage_id)

    async def mis_registros(
        self, alumno_id: int, *, limit: int | None = None, antes_de_id: int | None = None
    ) -> list[Usage]:
        if antes_de_id is not None:
            limite = await self.usos.find_by_id(antes_de_id)
            # Mismo error si no existe o es ajeno: no revela registros de otros alumnos.
            if limite is None or limite.alumno_id != alumno_id:
                raise BadRequestError("antesDeId inválido")
        return await self.usos.list_by_alumno(alumno_id, limit=limit, antes_de_id=antes_de_id)

    async def historial(
        self,
        *,
        equipo_id: int | None = None,
        alumno_id: int | None = None,
        alumno: str | None = None,
        laboratorio: str | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str = "inicio",
        descendente: bool = True,
        pagina: int = 1,
        tamano: int = 20,
    ) -> tuple[list[Usage], int]:
        """HU-AD-08: registros de uso para el administrador, por páginas."""
        texto = alumno.strip() if alumno is not None else ""
        if len(texto) > MAX_BUSQUEDA or "\x00" in texto:
            raise BadRequestError("Búsqueda inválida")
        laboratorio = laboratorio.strip() if laboratorio else None
        if laboratorio is not None and "\x00" in laboratorio:
            raise BadRequestError("Laboratorio inválido")
        return await self.usos.list_history(
            equipo_id=equipo_id,
            alumno_id=alumno_id,
            alumno=texto or None,
            laboratorio=laboratorio or None,
            desde=self._utc(desde),
            hasta=self._utc(hasta),
            orden=orden,
            descendente=descendente,
            limit=tamano,
            offset=(pagina - 1) * tamano,
        )

    @staticmethod
    def _utc(fecha: datetime | None) -> datetime | None:
        """La base guarda UTC sin zona; una fecha sin zona ya se considera UTC."""
        if fecha is None or fecha.tzinfo is None:
            return fecha
        try:
            return fecha.astimezone(UTC).replace(tzinfo=None)
        except OverflowError as exc:
            raise BadRequestError("El rango de fechas no es válido") from exc
