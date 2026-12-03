from functools import lru_cache
from pathlib import Path
from typing import Self

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_INSECURE_JWT_SECRETS = {
    "dev-secret-cambiar-en-produccion-32-bytes-minimo",
    "cambia-este-secreto-por-uno-de-32-bytes-o-mas",
    "cambia-este-secreto-en-produccion-32-bytes-minimo",
}


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables / .env."""

    app_env: str = "development"

    database_url: str = "postgresql+asyncpg://scei:scei_dev@localhost:5432/scei_qr"
    direct_url: str | None = None

    jwt_secret: str = "dev-secret-cambiar-en-produccion-32-bytes-minimo"
    jwt_expiration: str = "8h"

    port: int = 3000
    cors_origin: str = "*"
    docs_enabled: bool = True

    storage_driver: str = "local"
    upload_dir: str = "uploads"

    firebase_service_account: str | None = None
    seed_on_start: bool = False

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() in {"production", "prod"}

    @property
    def cors_origins(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origin.split(",") if origin.strip()]

    @property
    def upload_path(self) -> Path:
        return Path(self.upload_dir).resolve()

    @property
    def docs_available(self) -> bool:
        """Swagger/OpenAPI are never exposed in production."""
        return self.docs_enabled and not self.is_production

    @model_validator(mode="after")
    def _validate_production(self) -> Self:
        if not self.is_production:
            return self

        problems: list[str] = []

        secret = self.jwt_secret.strip()
        if secret in _INSECURE_JWT_SECRETS or len(secret) < 32:
            problems.append(
                "JWT_SECRET inseguro: define uno nuevo de al menos 32 caracteres "
                '(python -c "import secrets; print(secrets.token_hex(32))").'
            )

        origins = self.cors_origins
        if not origins or "*" in origins:
            problems.append(
                "CORS_ORIGIN no puede estar vacío ni ser '*' en producción; indica el "
                "origen real de la app (por ejemplo https://app.tudominio.com)."
            )

        if problems:
            raise ValueError("Configuración de producción inválida: " + " ".join(problems))

        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
