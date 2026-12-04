from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables / .env."""

    database_url: str = "postgresql+asyncpg://scei:scei_dev@localhost:5432/scei_qr"
    direct_url: str | None = None

    jwt_secret: str = "dev-secret-cambiar-en-produccion-32-bytes-minimo"
    jwt_expiration: str = "8h"

    port: int = 3000
    cors_origin: str = "*"

    storage_driver: str = "local"
    upload_dir: str = "uploads"

    firebase_service_account: str | None = None
    seed_on_start: bool = False

    # HU-AL-04: un uso activo por más de estas horas se cierra solo; la revisión corre
    # cada `uso_cierre_intervalo` segundos (0 la desactiva).
    uso_max_horas: float = 4
    uso_cierre_intervalo: int = 300

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    @field_validator("storage_driver")
    @classmethod
    def validar_storage_driver(cls, value: str) -> str:
        driver = value.strip().lower()
        if driver != "local":
            raise ValueError(f'STORAGE_DRIVER="{value}" no está soportado. Usa "local".')
        return driver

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
