from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from fastapi import Depends
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.application.services.auth_service import AuthService
from app.application.services.avisos_service import AvisosIncidencias, AvisosUsos
from app.application.services.equipos_service import EquiposService
from app.application.services.exportacion_service import ExportacionService
from app.application.services.incidencias_service import IncidenciasService
from app.application.services.limite_login import LimiteIntentosLogin
from app.application.services.notificaciones_service import NotificacionesService
from app.application.services.reportes_service import ReportesService
from app.application.services.usos_service import UsosService
from app.application.services.usuarios_service import UsuariosService
from app.core.config import settings
from app.core.security import decode_access_token
from app.domain.enums import Rol
from app.domain.exceptions import ForbiddenError, UnauthorizedError
from app.infrastructure.db.repositories import (
    SqlAlchemyEquipmentRepository,
    SqlAlchemyIncidentRepository,
    SqlAlchemyReportRepository,
    SqlAlchemyUsageRepository,
    SqlAlchemyUserRepository,
)
from app.infrastructure.db.session import SessionLocal, get_session
from app.infrastructure.exports.pdf import PdfExporter
from app.infrastructure.exports.qr_labels import QrLabelExporter
from app.infrastructure.exports.tabla import TablaExporter
from app.infrastructure.exports.xlsx import XlsxExporter
from app.infrastructure.notifications.despacho import DespachoPush
from app.infrastructure.notifications.fcm import FcmNotifier
from app.infrastructure.qr import QrCodeGenerator
from app.infrastructure.storage.local import LocalStorage

_bearer = HTTPBearer(auto_error=False)


@dataclass(frozen=True)
class CurrentUser:
    user_id: int
    username: str
    role: Rol


def get_user_repository(session: AsyncSession = Depends(get_session)) -> SqlAlchemyUserRepository:
    return SqlAlchemyUserRepository(session)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
    users: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> CurrentUser:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError()
    try:
        payload = decode_access_token(credentials.credentials)
        user_id = int(payload["sub"])
    except Exception as exc:
        raise UnauthorizedError() from exc
    # HU-ST-01: el token dura horas; una cuenta desactivada deja de servir de inmediato, y el rol
    # es el vigente, no el que tenía al iniciar sesión.
    user = await users.find_by_id(user_id)
    if user is None or not user.activo:
        raise UnauthorizedError()
    # HU-GEN-02: un token anterior al último cierre de sesión (o sin versión) ya no sirve.
    version = payload.get("ver")
    if type(version) is not int or version != user.sesion_version:
        raise UnauthorizedError()
    return CurrentUser(user_id=user.id, username=user.username, role=user.rol)


def require_roles(*roles: Rol) -> Callable[..., Awaitable[CurrentUser]]:
    async def dependency(user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
        if user.role not in roles:
            raise ForbiddenError()
        return user

    return dependency


def get_equipment_repository(
    session: AsyncSession = Depends(get_session),
) -> SqlAlchemyEquipmentRepository:
    return SqlAlchemyEquipmentRepository(session)


def get_usage_repository(session: AsyncSession = Depends(get_session)) -> SqlAlchemyUsageRepository:
    return SqlAlchemyUsageRepository(session)


def get_incident_repository(
    session: AsyncSession = Depends(get_session),
) -> SqlAlchemyIncidentRepository:
    return SqlAlchemyIncidentRepository(session)


def get_report_repository(
    session: AsyncSession = Depends(get_session),
) -> SqlAlchemyReportRepository:
    return SqlAlchemyReportRepository(session)


# Uno para toda la API: los fallos se cuentan entre peticiones.
limite_login = LimiteIntentosLogin(settings.login_max_intentos, settings.login_bloqueo_minutos * 60)


def get_auth_service(
    users: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> AuthService:
    return AuthService(users, limite_login)


def get_storage() -> LocalStorage:
    return LocalStorage()


# HU-AL-09 y HU-ST-08: uno por proceso; main.py lo inicializa al arrancar.
notificador = FcmNotifier(settings)


async def _limpiar_tokens(tokens: Sequence[str]) -> None:
    """Tokens vencidos: el envío corre después de la petición, con su propia sesión."""
    async with SessionLocal() as session:
        await SqlAlchemyUserRepository(session).clear_fcm_tokens(tokens)


_despacho = DespachoPush(notificador, _limpiar_tokens)


def get_despacho() -> DespachoPush:
    return _despacho


def get_avisos(
    usuarios: SqlAlchemyUserRepository = Depends(get_user_repository),
    despacho: DespachoPush = Depends(get_despacho),
) -> AvisosIncidencias:
    return AvisosIncidencias(usuarios, despacho)


def get_avisos_usos(
    usuarios: SqlAlchemyUserRepository = Depends(get_user_repository),
    despacho: DespachoPush = Depends(get_despacho),
) -> AvisosUsos:
    return AvisosUsos(usuarios, despacho)


def get_equipos_service(
    equipos: SqlAlchemyEquipmentRepository = Depends(get_equipment_repository),
    avisos_usos: AvisosUsos = Depends(get_avisos_usos),
) -> EquiposService:
    return EquiposService(equipos, QrCodeGenerator(), QrLabelExporter(), avisos_usos)


def get_usos_service(
    usos: SqlAlchemyUsageRepository = Depends(get_usage_repository),
    equipos: SqlAlchemyEquipmentRepository = Depends(get_equipment_repository),
    avisos_usos: AvisosUsos = Depends(get_avisos_usos),
) -> UsosService:
    return UsosService(usos, equipos, avisos_usos)


async def cerrar_usos_vencidos() -> int:
    """HU-AL-04: una revisión del cierre automático, con su propia sesión."""
    async with SessionLocal() as session:
        servicio = UsosService(
            SqlAlchemyUsageRepository(session),
            SqlAlchemyEquipmentRepository(session),
            AvisosUsos(SqlAlchemyUserRepository(session), _despacho),
        )
        return len(await servicio.cerrar_vencidos())


def get_usuarios_service(
    users: SqlAlchemyUserRepository = Depends(get_user_repository),
    incidencias: SqlAlchemyIncidentRepository = Depends(get_incident_repository),
    avisos: AvisosIncidencias = Depends(get_avisos),
) -> UsuariosService:
    return UsuariosService(users, incidencias, avisos)


def get_incidencias_service(
    incidencias: SqlAlchemyIncidentRepository = Depends(get_incident_repository),
    equipos: SqlAlchemyEquipmentRepository = Depends(get_equipment_repository),
    storage: LocalStorage = Depends(get_storage),
    avisos: AvisosIncidencias = Depends(get_avisos),
) -> IncidenciasService:
    return IncidenciasService(incidencias, equipos, storage, avisos)


def get_exportacion_service(
    usos: UsosService = Depends(get_usos_service),
    incidencias: IncidenciasService = Depends(get_incidencias_service),
    equipos: SqlAlchemyEquipmentRepository = Depends(get_equipment_repository),
    usuarios: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> ExportacionService:
    """HU-AD-11."""
    return ExportacionService(usos, incidencias, equipos, usuarios, TablaExporter())


def get_reportes_service(
    reports: SqlAlchemyReportRepository = Depends(get_report_repository),
) -> ReportesService:
    return ReportesService(reports, XlsxExporter(), PdfExporter())


def get_notificaciones_service(
    users: SqlAlchemyUserRepository = Depends(get_user_repository),
) -> NotificacionesService:
    return NotificacionesService(users)
