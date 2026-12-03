import logging

from app.domain.entities import Incident
from app.domain.enums import EstadoIncidencia, Rol
from app.domain.exceptions import ConflictError, NotFoundError
from app.domain.ports.notifications import Notifier
from app.domain.ports.repositories import (
    EquipmentRepository,
    IncidentRepository,
    UserRepository,
)
from app.domain.rules import estados_permitidos

logger = logging.getLogger(__name__)


class IncidenciasService:
    def __init__(
        self,
        incidencias: IncidentRepository,
        equipos: EquipmentRepository,
        users: UserRepository,
        notifier: Notifier,
    ) -> None:
        self.incidencias = incidencias
        self.equipos = equipos
        self.users = users
        self.notifier = notifier

    async def crear(
        self,
        *,
        equipo_id: int,
        titulo: str,
        descripcion: str,
        reportada_por_id: int,
        foto_url: str | None,
    ) -> Incident:
        equipo = await self.equipos.find_by_id(equipo_id)
        if equipo is None:
            raise NotFoundError(f"Equipo {equipo_id} no encontrado")
        incidencia = await self.incidencias.create(
            equipo_id=equipo_id,
            reportada_por_id=reportada_por_id,
            titulo=titulo,
            descripcion=descripcion,
            foto_url=foto_url,
        )
        logger.info(
            "incidencia_creada id=%s equipo_id=%s reportada_por_id=%s",
            incidencia.id,
            equipo_id,
            reportada_por_id,
        )
        await self._notify_support(incidencia)
        return incidencia

    async def _notify_support(self, incidencia: Incident) -> None:
        if not self.notifier.enabled:
            return
        try:
            soportes = await self.users.find_all(rol=Rol.SOPORTE, activo=True, q=None)
            tokens = [user.fcm_token for user in soportes if user.fcm_token]
            if tokens:
                await self.notifier.send_incident_update(
                    incident_id=incidencia.id,
                    message=f"Nueva incidencia: {incidencia.titulo}",
                    tokens=tokens,
                )
        except Exception:
            logger.exception("Error notificando a soporte la incidencia %s", incidencia.id)

    async def _notify_reporter(self, incidencia: Incident, message: str) -> None:
        if not self.notifier.enabled:
            return
        try:
            reporter = await self.users.find_by_id(incidencia.reportada_por_id)
            if reporter is not None and reporter.fcm_token:
                await self.notifier.send_incident_update(
                    incident_id=incidencia.id,
                    message=message,
                    tokens=[reporter.fcm_token],
                )
        except Exception:
            logger.exception(
                "Error notificando al reportante la incidencia %s", incidencia.id
            )

    async def mis_reportes(self, user_id: int) -> list[Incident]:
        return await self.incidencias.list_by_reporter(user_id)

    async def find_all(
        self, *, estado: EstadoIncidencia | None, equipo_id: int | None
    ) -> list[Incident]:
        return await self.incidencias.list_filtered(estado=estado, equipo_id=equipo_id)

    async def find_one(self, incident_id: int) -> Incident:
        incidencia = await self.incidencias.find_by_id(incident_id)
        if incidencia is None:
            raise NotFoundError(f"Incidencia {incident_id} no encontrada")
        return incidencia

    async def tomar(self, incident_id: int, tecnico_id: int) -> Incident:
        await self.find_one(incident_id)
        taken = await self.incidencias.take(incident_id, tecnico_id)
        if not taken:
            raise ConflictError("La incidencia ya fue tomada por otro técnico o cambió de estado")
        logger.info("incidencia_tomada id=%s tecnico_id=%s", incident_id, tecnico_id)
        incidencia = await self.find_one(incident_id)
        await self._notify_reporter(incidencia, "Tu incidencia fue tomada por soporte.")
        return incidencia

    async def cambiar_estado(self, incident_id: int, estado: EstadoIncidencia) -> Incident:
        incidencia = await self.find_one(incident_id)
        permitidas = estados_permitidos(incidencia.estado)
        if estado not in permitidas:
            validas = ", ".join(item.value for item in permitidas) or "ninguno (resuelta)"
            raise ConflictError(
                f"Transición no permitida: {incidencia.estado.value} → {estado.value}. "
                f"Estados válidos desde aquí: {validas}"
            )
        actualizada = await self.incidencias.change_state(incident_id, estado)
        logger.info(
            "incidencia_estado id=%s de=%s a=%s",
            incident_id,
            incidencia.estado.value,
            estado.value,
        )
        await self._notify_reporter(
            actualizada,
            f"Tu incidencia cambió al estado {estado.value}.",
        )
        return actualizada

    async def registrar_solucion(
        self, incident_id: int, solucion: str, tecnico_id: int
    ) -> Incident:
        incidencia = await self.find_one(incident_id)
        if incidencia.estado != EstadoIncidencia.EN_ATENCION:
            raise ConflictError(
                "Solo puede registrarse solución en una incidencia EN_ATENCION. "
                f"Estado actual: {incidencia.estado.value}."
            )
        effective_technician = incidencia.atendida_por_id or tecnico_id
        resuelta = await self.incidencias.add_solution(incident_id, solucion, effective_technician)
        logger.info(
            "incidencia_solucion id=%s tecnico_id=%s",
            incident_id,
            effective_technician,
        )
        await self._notify_reporter(
            resuelta,
            "Se registró una solución para tu incidencia.",
        )
        return resuelta

    async def historial(
        self, *, estado: EstadoIncidencia | None, tecnico_id: int | None
    ) -> list[Incident]:
        return await self.incidencias.list_history(estado=estado, tecnico_id=tecnico_id)
