from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Protocol

from app.domain.entities import (
    Equipment,
    EquipmentUsageCount,
    Incident,
    IncidentChange,
    IncidentNote,
    Usage,
    User,
)
from app.domain.enums import CierreUso, EstadoIncidencia, Rol, TipoIncidencia

# Clave de `values` en las actualizaciones de usuario: con `True`, además de guardar los cambios
# se cierran todas las sesiones de la cuenta (HU-GEN-02).
CERRAR_SESIONES = "cerrar_sesiones"


class UserRepository(Protocol):
    async def find_all(
        self, *, rol: Rol | None, activo: bool | None, q: str | None
    ) -> list[User]: ...

    async def find_by_id(self, user_id: int) -> User | None: ...

    async def find_by_username(self, username: str) -> User | None: ...

    async def find_by_login(self, identifier: str) -> User | None: ...

    async def find_by_fcm_token(self, token: str) -> User | None: ...

    async def exists_username(self, username: str, *, exclude_id: int | None = None) -> bool: ...

    async def exists_correo(self, correo: str, *, exclude_id: int | None = None) -> bool: ...

    async def exists_matricula(self, matricula: str, *, exclude_id: int | None = None) -> bool: ...

    async def create(
        self,
        *,
        username: str,
        password_hash: str,
        full_name: str,
        rol: Rol,
        activo: bool,
        correo: str | None = None,
        matricula: str | None = None,
    ) -> User: ...

    async def update(self, user_id: int, values: dict[str, Any]) -> User: ...

    async def update_liberando(
        self, user_id: int, values: dict[str, Any], *, autor_id: int, motivo: str
    ) -> tuple[User, list[int]]: ...

    async def update_cerrando_uso(
        self, user_id: int, values: dict[str, Any], *, autor_id: int | None
    ) -> tuple[User, Usage | None]: ...

    async def update_fcm_token(self, user_id: int, token: str) -> bool:
        """Asigna el token; si lo tenía otro usuario (mismo teléfono), se le quita."""
        ...

    async def clear_fcm_token(self, user_id: int) -> None: ...

    async def clear_fcm_tokens(self, tokens: Sequence[str]) -> None: ...

    async def cerrar_sesiones(self, user_id: int) -> None: ...


class EquipmentRepository(Protocol):
    async def find_all(
        self,
        *,
        activo: bool | None,
        q: str | None,
        ubicacion: str | None,
        laboratorio: str | None = None,
    ) -> list[Equipment]: ...

    async def find_by_id(self, equipment_id: int) -> Equipment | None: ...

    async def find_by_code(self, codigo: str) -> Equipment | None: ...

    async def find_by_qr_token(self, qr_token: str) -> Equipment | None: ...

    async def create(
        self,
        *,
        codigo: str,
        nombre: str,
        descripcion: str | None,
        ubicacion: str,
        qr_token: str,
        laboratorio: str | None = None,
    ) -> Equipment: ...

    async def update(self, equipment_id: int, values: dict[str, Any]) -> Equipment: ...

    async def update_qr_token(self, equipment_id: int, qr_token: str) -> Equipment: ...

    async def update_cerrando_uso(
        self, equipment_id: int, values: dict[str, Any], *, autor_id: int | None
    ) -> tuple[Equipment, Usage | None]: ...


class UsageRepository(Protocol):
    async def find_active_by_alumno(self, alumno_id: int) -> Usage | None: ...

    async def find_active_by_equipo(self, equipo_id: int) -> Usage | None: ...

    async def find_by_id(self, usage_id: int) -> Usage | None: ...

    async def find_by_idempotency_key(
        self, alumno_id: int, idempotency_key: str
    ) -> Usage | None: ...

    async def create(
        self, *, alumno_id: int, equipo_id: int, idempotency_key: str | None = None
    ) -> Usage: ...

    async def finalize(
        self, usage_id: int, *, cierre: CierreUso, cerrado_por_id: int | None
    ) -> Usage | None: ...

    async def cerrar_vencidos(
        self,
        limite: timedelta,
        *,
        alumno_id: int | None = None,
        equipo_id: int | None = None,
    ) -> list[Usage]: ...

    async def list_by_alumno(
        self, alumno_id: int, *, limit: int | None = None, antes_de_id: int | None = None
    ) -> list[Usage]: ...

    async def list_history(
        self,
        *,
        equipo_id: int | None = None,
        alumno_id: int | None = None,
        alumno: str | None = None,
        laboratorio: str | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str = "inicio",
        descendente: bool = True,
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[Usage], int]: ...


class IncidentRepository(Protocol):
    async def create(
        self,
        *,
        equipo_id: int,
        reportada_por_id: int,
        tipo: TipoIncidencia,
        titulo: str,
        descripcion: str,
        foto_url: str | None,
        idempotency_key: str | None = None,
    ) -> Incident: ...

    async def find_by_idempotency_key(
        self, reportada_por_id: int, idempotency_key: str
    ) -> Incident | None: ...

    async def find_by_id(self, incident_id: int) -> Incident | None: ...

    async def list_by_reporter(self, user_id: int) -> list[Incident]: ...

    async def list_filtered(
        self,
        *,
        estado: EstadoIncidencia | None,
        equipo_id: int | None,
        laboratorio: str | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        tecnico_id: int | None = None,
        abiertas: bool = False,
        por_resolucion: bool = False,
        folio: tuple[int, int | None] | None = None,
        texto: str | None = None,
    ) -> list[Incident]: ...

    async def list_supervision(
        self,
        *,
        estado: EstadoIncidencia | None = None,
        laboratorio: str | None = None,
        tecnico_id: int | None = None,
        sin_asignar: bool = False,
        horas_atraso: int | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str | None = None,
        descendente: bool = False,
        limit: int = 20,
        offset: int = 0,
    ) -> tuple[list[Incident], int]: ...

    async def list_laboratories(self) -> list[str]: ...

    async def list_history(
        self, *, estado: EstadoIncidencia | None, tecnico_id: int | None
    ) -> list[Incident]: ...

    async def list_changes(self, incident_id: int) -> list[IncidentChange]: ...

    async def list_notes(self, incident_id: int) -> list[IncidentNote]: ...

    async def find_note_by_key(
        self, incident_id: int, autor_id: int, idempotency_key: str
    ) -> IncidentNote | None: ...

    async def add_note(
        self, incident_id: int, *, autor_id: int, texto: str, idempotency_key: str | None
    ) -> IncidentNote: ...

    async def take(self, incident_id: int, tecnico_id: int) -> bool: ...

    async def change_state(
        self,
        incident_id: int,
        *,
        anterior: EstadoIncidencia,
        nuevo: EstadoIncidencia,
        autor_id: int,
    ) -> bool: ...

    async def add_solution(
        self, incident_id: int, solucion: str, *, tecnico_id: int, autor_id: int
    ) -> bool: ...


class ReportRepository(Protocol):
    async def get_estadisticas(self) -> dict[str, Any]: ...

    async def get_dashboard(
        self, *, desde: datetime | None = None, hasta: datetime | None = None
    ) -> dict[str, Any]: ...

    async def get_equipment_usage_counts(self) -> list[EquipmentUsageCount]: ...

    async def list_usages_for_export(self) -> list[Usage]: ...

    async def list_incidents_for_export(self) -> list[Incident]: ...
