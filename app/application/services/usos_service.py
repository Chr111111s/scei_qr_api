import logging
from datetime import UTC, datetime, timedelta

from app.core.config import settings
from app.domain.entities import Equipment, Usage
from app.domain.enums import CierreUso
from app.domain.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.domain.ports.push import AvisosUsosPort
from app.domain.ports.repositories import EquipmentRepository, UsageRepository

logger = logging.getLogger(__name__)

MAX_BUSQUEDA = 100
OTRA_VEZ = "Si sigues en el equipo, escanea su QR de nuevo."


def horas_texto(horas: float) -> str:
    """4 → "4 horas", 1 → "1 hora", 1.5 → "1.5 horas"."""
    numero = f"{horas:g}"
    return f"{numero} hora" if horas == 1 else f"{numero} horas"


class UsosService:
    def __init__(
        self,
        usos: UsageRepository,
        equipos: EquipmentRepository,
        avisos: AvisosUsosPort | None = None,
        max_horas: float | None = None,
    ) -> None:
        self.usos = usos
        self.equipos = equipos
        self.avisos = avisos
        self.max_horas = settings.uso_max_horas if max_horas is None else max_horas

    @property
    def limite(self) -> timedelta:
        return timedelta(hours=self.max_horas)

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

        # HU-AL-04: un uso olvidado no bloquea al alumno ni al equipo.
        await self._cerrar_vencidos(alumno_id=alumno_id, equipo_id=equipo.id)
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
                # Quien escanea no puede finalizar un uso ajeno (HU-AL-04): solo el dueño,
                # administración o el cierre automático lo liberan.
                f'El equipo "{equipo.codigo}" ya está en uso por otro alumno. '
                "Pide a administración que lo finalice o espera a que se libere."
            )
        return None

    async def finalizar(self, usage_id: int, alumno_id: int) -> Usage:
        uso = await self.usos.find_by_id(usage_id)
        if uso is None:
            raise NotFoundError(f"Uso {usage_id} no encontrado")
        if uso.alumno_id != alumno_id:
            raise ForbiddenError("Solo puede finalizar sus propios usos")
        return await self._finalizar(uso, CierreUso.ALUMNO, alumno_id)

    async def finalizar_admin(self, usage_id: int, admin_id: int) -> Usage:
        """HU-AL-04: el administrador cierra un uso que el alumno olvidó."""
        uso = await self.usos.find_by_id(usage_id)
        if uso is None:
            raise NotFoundError(f"Uso {usage_id} no encontrado")
        cerrado = await self._finalizar(uso, CierreUso.ADMIN, admin_id)
        await self._avisar(cerrado, f"Lo finalizó administración. {OTRA_VEZ}")
        return cerrado

    async def _finalizar(self, uso: Usage, cierre: CierreUso, autor_id: int) -> Usage:
        # Si ya cumplió el máximo, termina como cierre automático y no con la hora de ahora.
        await self._cerrar_vencidos(alumno_id=uso.alumno_id)
        cerrado = await self.usos.finalize(uso.id, cierre=cierre, cerrado_por_id=autor_id)
        if cerrado is not None:
            return cerrado
        actual = await self.usos.find_by_id(uso.id)
        raise ConflictError(self._ya_cerrado(actual or uso))

    def _ya_cerrado(self, uso: Usage) -> str:
        if uso.cierre == CierreUso.AUTOMATICO:
            return f"El uso se cerró automáticamente al cumplir {horas_texto(self.max_horas)}."
        if uso.cierre == CierreUso.ADMIN:
            return "Administración ya finalizó este uso."
        return "El uso ya fue finalizado"

    async def cerrar_vencidos(self) -> list[Usage]:
        """HU-AL-04: la revisión periódica; devuelve los que cerró."""
        return await self._cerrar_vencidos()

    async def _cerrar_vencidos(
        self, *, alumno_id: int | None = None, equipo_id: int | None = None
    ) -> list[Usage]:
        cerrados = await self.usos.cerrar_vencidos(
            self.limite, alumno_id=alumno_id, equipo_id=equipo_id
        )
        detalle = f"Pasaron {horas_texto(self.max_horas)} sin finalizarlo. {OTRA_VEZ}"
        for uso in cerrados:
            await self._avisar(uso, detalle)
        return cerrados

    async def _avisar(self, uso: Usage, detalle: str) -> None:
        """Avisar nunca hace fallar lo que ya se guardó."""
        if self.avisos is None:
            return
        try:
            await self.avisos.uso_cerrado(uso, detalle)
        except Exception:
            logger.exception("No se pudo avisar el cierre del uso %s", uso.id)

    async def mis_registros(
        self, alumno_id: int, *, limit: int | None = None, antes_de_id: int | None = None
    ) -> list[Usage]:
        if antes_de_id is not None:
            limite = await self.usos.find_by_id(antes_de_id)
            # Mismo error si no existe o es ajeno: no revela registros de otros alumnos.
            if limite is None or limite.alumno_id != alumno_id:
                raise BadRequestError("antesDeId inválido")
        await self._cerrar_vencidos(alumno_id=alumno_id)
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
        await self._cerrar_vencidos()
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
