from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.domain.enums import EstadoIncidencia, Rol

_FORMATO_CORREO = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"
_FORMATO_MATRICULA = r"^[A-Z0-9]{6,12}$"
_PASSWORD_MIN_LENGTH = 8


def _normalizar_correo(value: str | None) -> str | None:
    return value.strip().lower() if isinstance(value, str) else value


def _normalizar_matricula(value: str | None) -> str | None:
    return value.strip().upper() if isinstance(value, str) else value


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class LoginRequest(StrictModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=6)


class CreateUsuarioRequest(StrictModel):
    username: str = Field(min_length=1)
    password: str = Field(min_length=_PASSWORD_MIN_LENGTH)
    full_name: str = Field(alias="fullName", min_length=1)
    correo: str | None = Field(default=None, pattern=_FORMATO_CORREO, max_length=254)
    matricula: str | None = Field(default=None, pattern=_FORMATO_MATRICULA)
    rol: Rol
    activo: bool | None = None

    @field_validator("correo", mode="before")
    @classmethod
    def normalizar_correo(cls, value: str | None) -> str | None:
        return _normalizar_correo(value)

    @field_validator("matricula", mode="before")
    @classmethod
    def normalizar_matricula(cls, value: str | None) -> str | None:
        return _normalizar_matricula(value)


class UpdateUsuarioRequest(StrictModel):
    username: str | None = Field(default=None, min_length=1)
    password: str | None = Field(default=None, min_length=_PASSWORD_MIN_LENGTH)
    full_name: str | None = Field(default=None, alias="fullName", min_length=1)
    correo: str | None = Field(default=None, pattern=_FORMATO_CORREO, max_length=254)
    matricula: str | None = Field(default=None, pattern=_FORMATO_MATRICULA)
    rol: Rol | None = None
    activo: bool | None = None

    @field_validator("correo", mode="before")
    @classmethod
    def normalizar_correo(cls, value: str | None) -> str | None:
        return _normalizar_correo(value)

    @field_validator("matricula", mode="before")
    @classmethod
    def normalizar_matricula(cls, value: str | None) -> str | None:
        return _normalizar_matricula(value)


class CreateEquipoRequest(StrictModel):
    codigo: str = Field(min_length=1)
    nombre: str = Field(min_length=1)
    descripcion: str | None = None
    ubicacion: str = Field(min_length=1)
    laboratorio: str | None = Field(default=None, max_length=120)


class UpdateEquipoRequest(StrictModel):
    codigo: str | None = Field(default=None, min_length=1)
    nombre: str | None = Field(default=None, min_length=1)
    descripcion: str | None = None
    ubicacion: str | None = Field(default=None, min_length=1)
    laboratorio: str | None = Field(default=None, max_length=120)
    activo: bool | None = None

    @field_validator("laboratorio", mode="before")
    @classmethod
    def laboratorio_obligatorio(cls, value: object) -> object:
        # HU-AD-04 lo exige al registrar; al editar (HU-AD-05) se puede cambiar, no quitar.
        # Solo corre si el PATCH lo trae: omitirlo deja el laboratorio como está.
        if value is None or (isinstance(value, str) and not value.strip()):
            raise ValueError("El laboratorio es obligatorio")
        return value.strip() if isinstance(value, str) else value


class IniciarUsoRequest(StrictModel):
    qr_token: str = Field(alias="qrToken", min_length=1)
    idempotency_key: str | None = Field(
        default=None, alias="idempotencyKey", min_length=1, max_length=128
    )

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def normalizar_idempotency_key(cls, value: str | None) -> str | None:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class CambiarEstadoRequest(StrictModel):
    estado: EstadoIncidencia


class RegistrarSolucionRequest(StrictModel):
    solucion: str = Field(min_length=1)


class AgregarNotaRequest(StrictModel):
    texto: str
    idempotency_key: str | None = Field(default=None, alias="idempotencyKey", max_length=128)

    @field_validator("idempotency_key", mode="before")
    @classmethod
    def normalizar_idempotency_key(cls, value: str | None) -> str | None:
        if isinstance(value, str):
            value = value.strip()
            return value or None
        return value


class RegistrarTokenRequest(StrictModel):
    token: str = Field(min_length=1)
