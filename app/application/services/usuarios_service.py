import logging
from typing import Any

from app.core.security import hash_password
from app.domain.entities import User
from app.domain.enums import Rol
from app.domain.exceptions import BadRequestError, ConflictError, NotFoundError
from app.domain.ports.push import AvisosIncidenciasPort
from app.domain.ports.repositories import (
    CERRAR_SESIONES,
    IncidentRepository,
    UserRepository,
)

logger = logging.getLogger(__name__)

_CORREO_REQUERIDO_SOPORTE = "El correo es obligatorio para el personal de soporte"


class UsuariosService:
    def __init__(
        self,
        users: UserRepository,
        incidencias: IncidentRepository | None = None,
        avisos: AvisosIncidenciasPort | None = None,
    ) -> None:
        self.users = users
        self.incidencias = incidencias
        self.avisos = avisos

    async def find_all(self, *, rol: Rol | None, activo: bool | None, q: str | None) -> list[User]:
        return await self.users.find_all(rol=rol, activo=activo, q=q)

    async def find_one(self, user_id: int) -> User:
        user = await self.users.find_by_id(user_id)
        if user is None:
            raise NotFoundError(f"Usuario {user_id} no encontrado")
        return user

    async def create(
        self,
        *,
        username: str,
        password: str,
        full_name: str,
        rol: Rol,
        activo: bool | None,
        correo: str | None = None,
        matricula: str | None = None,
    ) -> User:
        if rol == Rol.SOPORTE and not correo:
            raise BadRequestError(_CORREO_REQUERIDO_SOPORTE)
        if await self.users.exists_username(username):
            raise ConflictError(f'El usuario "{username}" ya existe')
        if correo is not None and await self.users.exists_correo(correo):
            raise ConflictError(f'El correo "{correo}" ya existe')
        if matricula is not None and await self.users.exists_matricula(matricula):
            raise ConflictError(f'La matrícula "{matricula}" ya existe')
        return await self.users.create(
            username=username,
            password_hash=hash_password(password),
            full_name=full_name,
            rol=rol,
            activo=True if activo is None else activo,
            correo=correo,
            matricula=matricula,
        )

    async def update(
        self,
        user_id: int,
        *,
        values: dict[str, Any],
        password: str | None,
        autor_id: int | None = None,
    ) -> tuple[User, list[int]]:
        """Devuelve el usuario y las incidencias que regresaron a Pendiente (HU-AD-03)."""
        user = await self.find_one(user_id)

        if "rol" in values or "correo" in values:
            nuevo_rol = values.get("rol") or user.rol
            nuevo_correo = values["correo"] if "correo" in values else user.correo
            if nuevo_rol == Rol.SOPORTE and not nuevo_correo:
                raise BadRequestError(_CORREO_REQUERIDO_SOPORTE)

        username = values.get("username")
        if username is not None and await self.users.exists_username(username, exclude_id=user_id):
            raise ConflictError(f'El usuario "{username}" ya existe')

        correo = values.get("correo")
        if correo is not None and await self.users.exists_correo(correo, exclude_id=user_id):
            raise ConflictError(f'El correo "{correo}" ya existe')

        matricula = values.get("matricula")
        if matricula is not None and await self.users.exists_matricula(
            matricula, exclude_id=user_id
        ):
            raise ConflictError(f'La matrícula "{matricula}" ya existe')

        clean_values = {key: value for key, value in values.items() if value is not None}
        if password:
            clean_values["password_hash"] = hash_password(password)
            # Quien entró con la contraseña anterior no sigue dentro (HU-AD-03).
            clean_values[CERRAR_SESIONES] = True

        if self._deja_de_ser_alumno(user, clean_values):
            # HU-AL-04: un alumno dado de baja no conserva un equipo ocupado.
            actualizado, _ = await self.users.update_cerrando_uso(
                user_id, clean_values, autor_id=autor_id
            )
            return actualizado, []

        motivo = self._motivo_para_liberar(user, clean_values)
        if motivo is None or autor_id is None:
            return await self.users.update(user_id, clean_values), []
        actualizado, liberadas = await self.users.update_liberando(
            user_id, clean_values, autor_id=autor_id, motivo=motivo
        )
        await self._avisar_disponibles(liberadas)
        return actualizado, liberadas

    @staticmethod
    def _deja_de_ser_alumno(user: User, values: dict[str, Any]) -> bool:
        return user.rol == Rol.ALUMNO and (
            not values.get("activo", user.activo) or values.get("rol", user.rol) != Rol.ALUMNO
        )

    @staticmethod
    def _motivo_para_liberar(user: User, values: dict[str, Any]) -> str | None:
        """HU-AD-03: un técnico que deja de atender no puede quedarse con incidencias abiertas."""
        if user.rol != Rol.SOPORTE:
            return None
        if not values.get("activo", user.activo):
            return f"El técnico {user.full_name} fue dado de baja"
        if values.get("rol", user.rol) != Rol.SOPORTE:
            return f"{user.full_name} dejó de ser técnico de soporte"
        return None

    async def _avisar_disponibles(self, liberadas: list[int]) -> None:
        """Avisar nunca hace fallar lo que ya se guardó."""
        if self.avisos is None or self.incidencias is None:
            return
        for incidencia_id in liberadas:
            try:
                incidencia = await self.incidencias.find_by_id(incidencia_id)
                if incidencia is not None:
                    await self.avisos.incidencia_disponible(incidencia)
            except Exception:
                logger.exception("No se pudo avisar la incidencia liberada %s", incidencia_id)
