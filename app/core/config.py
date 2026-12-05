from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# HS256 pide una clave de al menos 32 bytes.
JWT_SECRET_MINIMO = 32
# Claves que alguna vez estuvieron en el código, docker-compose.yml o .env.example: son públicas.
CLAVES_PUBLICAS = frozenset(
    {
        "dev-secret-cambiar-en-produccion-32-bytes-minimo",
        "cambia-este-secreto-en-produccion-32-bytes-minimo",
        "cambia-este-secreto-por-uno-de-32-bytes-o-mas",
    }
)
_GENERAR_CLAVE = 'Genera una con: python -c "import secrets; print(secrets.token_hex(32))"'


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables / .env."""

    database_url: str = "postgresql+asyncpg://scei:scei_dev@localhost:5432/scei_qr"
    direct_url: str | None = None

    # HU-GEN-01: sin valor por defecto. Con una clave conocida cualquiera podría firmar un token
    # de administrador, así que el servidor no arranca sin una propia.
    # pydantic-settings valida también el valor por defecto: vacío, no arranca.
    jwt_secret: str = ""
    jwt_expiration: str = "8h"

    port: int = 3000
    cors_origin: str = "*"

    storage_driver: str = "local"
    upload_dir: str = "uploads"

    firebase_service_account: str | None = None
    seed_on_start: bool = False

    # HU-AL-01: con estos fallos seguidos (en una ventana de igual duración que el bloqueo) la
    # cuenta queda bloqueada estos minutos.
    login_max_intentos: int = 5
    login_bloqueo_minutos: int = 15

    # HU-AL-04: un uso activo por más de estas horas se cierra solo; la revisión corre
    # cada `uso_cierre_intervalo` segundos (0 la desactiva).
    uso_max_horas: float = 4
    uso_cierre_intervalo: int = 300

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
        # Un error de configuración no debe escribir en el log el valor rechazado (p. ej. la clave).
        hide_input_in_errors=True,
    )

    @field_validator("jwt_secret")
    @classmethod
    def validar_jwt_secret(cls, value: str) -> str:
        clave = value.strip()
        if not clave:
            raise ValueError(f"JWT_SECRET es obligatorio. {_GENERAR_CLAVE}")
        if clave in CLAVES_PUBLICAS:
            raise ValueError(
                f"JWT_SECRET usa un valor de ejemplo publicado en el repositorio. {_GENERAR_CLAVE}"
            )
        if len(clave) < JWT_SECRET_MINIMO:
            raise ValueError(
                f"JWT_SECRET debe tener al menos {JWT_SECRET_MINIMO} caracteres. {_GENERAR_CLAVE}"
            )
        return clave

    @field_validator("storage_driver")
    @classmethod
    def validar_storage_driver(cls, value: str) -> str:
        driver = value.strip().lower()
        if driver != "local":
            raise ValueError(f'STORAGE_DRIVER="{value}" no está soportado. Usa "local".')
        return driver

    @field_validator("login_max_intentos")
    @classmethod
    def validar_login_max_intentos(cls, value: int) -> int:
        if not 1 <= value <= 100:
            raise ValueError("LOGIN_MAX_INTENTOS debe estar entre 1 y 100.")
        return value

    @field_validator("login_bloqueo_minutos")
    @classmethod
    def validar_login_bloqueo_minutos(cls, value: int) -> int:
        if not 1 <= value <= 1440:
            raise ValueError("LOGIN_BLOQUEO_MINUTOS debe estar entre 1 y 1440 minutos.")
        return value

    @field_validator("uso_max_horas")
    @classmethod
    def validar_uso_max_horas(cls, value: float) -> float:
        if not 0 < value <= 24:
            raise ValueError("USO_MAX_HORAS debe estar entre 0 y 24 horas.")
        return value

    @field_validator("uso_cierre_intervalo")
    @classmethod
    def validar_uso_cierre_intervalo(cls, value: int) -> int:
        if value < 0:
            raise ValueError("USO_CIERRE_INTERVALO no puede ser negativo.")
        return value

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origin.split(",") if origin.strip()]

    @property
    def upload_path(self) -> Path:
        return Path(self.upload_dir).resolve()


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
