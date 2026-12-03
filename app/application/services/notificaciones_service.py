from app.domain.exceptions import BadRequestError, NotFoundError
from app.domain.ports.repositories import UserRepository

# Los tokens de FCM rondan los 160 caracteres.
MAX_TOKEN = 4096


class NotificacionesService:
    def __init__(self, users: UserRepository) -> None:
        self.users = users

    async def registrar_token(self, user_id: int, token: str) -> dict[str, bool]:
        """El último teléfono donde se inició sesión. Si el teléfono era de otra cuenta,
        deja de recibir los avisos de esa cuenta."""
        limpio = (token or "").strip()
        if (
            not limpio
            or len(limpio) > MAX_TOKEN
            or "\x00" in limpio
            or any(c.isspace() for c in limpio)
        ):
            raise BadRequestError("Token de notificaciones inválido")
        if not await self.users.update_fcm_token(user_id, limpio):
            raise NotFoundError(f"Usuario {user_id} no encontrado")
        return {"registered": True}

    async def quitar_token(self, user_id: int) -> None:
        """Al cerrar sesión: ese teléfono ya no recibe avisos de la cuenta."""
        await self.users.clear_fcm_token(user_id)
