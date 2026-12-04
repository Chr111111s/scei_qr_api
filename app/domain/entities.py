from dataclasses import dataclass
from datetime import datetime

from app.domain.enums import CierreUso, EstadoIncidencia, EstadoUso, Rol, TipoIncidencia


@dataclass(frozen=True)
class User:
    id: int
    username: str
    password_hash: str
    full_name: str
    rol: Rol
    activo: bool
    fcm_token: str | None
    created_at: datetime
    correo: str | None = None
    matricula: str | None = None
    sesion_version: int = 0


@dataclass(frozen=True)
class Equipment:
    id: int
    codigo: str
    nombre: str
    descripcion: str | None
    ubicacion: str
    qr_token: str
    activo: bool
    created_at: datetime
    laboratorio: str | None = None


@dataclass(frozen=True)
class UserSummary:
    id: int
    username: str
    full_name: str
    matricula: str | None = None


@dataclass(frozen=True)
class Usage:
    id: int
    alumno_id: int
    equipo_id: int
    inicio: datetime
    fin: datetime | None
    estado: EstadoUso
    equipo: Equipment | None = None
    alumno: UserSummary | None = None
    idempotency_key: str | None = None
    # HU-AL-04: nulos mientras sigue activo; `cerrado_por` es nulo en el cierre automático.
    cierre: CierreUso | None = None
    cerrado_por: UserSummary | None = None


@dataclass(frozen=True)
class Incident:
    id: int
    equipo_id: int
    reportada_por_id: int
    atendida_por_id: int | None
    titulo: str
    descripcion: str
    foto_url: str | None
    estado: EstadoIncidencia
    solucion: str | None
    creada_en: datetime
    actualizada_en: datetime
    equipo: Equipment | None = None
    reportada_por: UserSummary | None = None
    atendida_por: UserSummary | None = None
    tipo: TipoIncidencia = TipoIncidencia.OTRO
    resuelta_en: datetime | None = None

    @property
    def folio(self) -> str:
        """Único porque incluye el id; el año es el de creación y no reinicia la numeración."""
        return f"INC-{self.creada_en.year}-{self.id:04d}"


@dataclass(frozen=True)
class IncidentChange:
    """Cambio de estado de una incidencia; `anterior` es nulo en la creación."""

    anterior: EstadoIncidencia | None
    nuevo: EstadoIncidencia
    creado_en: datetime
    usuario: UserSummary | None = None
    motivo: str | None = None


@dataclass(frozen=True)
class IncidentNote:
    """HU-ST-06: nota agregada a una incidencia resuelta."""

    id: int
    texto: str
    creada_en: datetime
    autor: UserSummary | None = None


@dataclass(frozen=True)
class EquipmentUsageCount:
    equipment: Equipment
    usos: int
    incidencias: int


@dataclass(frozen=True)
class TablaExportable:
    """HU-AD-11: una tabla ya filtrada y en texto, lista para CSV o PDF."""

    titulo: str
    generado: str
    autor: str
    filtros: list[tuple[str, str]]
    orden: str
    columnas: list[str]
    filas: list[list[str]]
    # Proporción del ancho de cada columna en el PDF.
    anchos: list[float]
    # Las últimas columnas que solo van en el CSV (textos largos).
    solo_csv: int = 0


@dataclass(frozen=True)
class ReportData:
    equipos: list[EquipmentUsageCount]
    usos: list[Usage]
    incidencias: list[Incident]
