from app.application.services.limite_login import LimiteIntentosLogin
from app.core.security import create_access_token, verify_password
from app.domain.entities import User
from app.domain.exceptions import UnauthorizedError
from app.domain.ports.repositories import UserRepository


class AuthService:
    def __init__(self, users: UserRepository, limite: LimiteIntentosLogin) -> None:
        self.users = users
        self.limite = limite

    async def login(self, username: str, password: str) -> tuple[str, int, User]:
        # Demasiados fallos seguidos bloquean la cuenta un rato (responde 429).
        self.limite.intentar(username)
        user = await self.users.find_by_login(username)
        if user is None or not user.activo or not verify_password(password, user.password_hash):
            self.limite.fallo(username)
            raise UnauthorizedError("Usuario o contraseña incorrectos")
        self.limite.exito(username)

        token, expires_in = create_access_token(
            user_id=user.id,
            username=user.username,
            role=user.rol.value,
            version=user.sesion_version,
        )
        return token, expires_in, user

    async def logout(self, user_id: int) -> dict[str, str]:
        # HU-GEN-02: los tokens emitidos antes dejan de servir (en todos los teléfonos) y el
        # teléfono deja de recibir avisos.
        await self.users.cerrar_sesiones(user_id)
        return {"message": "Sesión cerrada"}
