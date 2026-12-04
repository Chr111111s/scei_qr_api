"""HU-AL-09 y HU-ST-08: notificaciones push."""

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol

from app.domain.entities import Incident, Usage


@dataclass(frozen=True)
class AvisoPush:
    """Una notificación para un teléfono. `datos` viaja oculto para abrir el detalle."""

    token: str
    titulo: str
    cuerpo: str
    datos: dict[str, str]


class PushPort(Protocol):
    async def enviar(self, avisos: Sequence[AvisoPush]) -> list[str]:
        """Envía los avisos y devuelve los tokens que ya no existen."""
        ...


class AvisosIncidenciasPort(Protocol):
    """Se llama solo cuando algo cambió de verdad, ya guardado."""

    async def incidencia_nueva(self, incidencia: Incident) -> None: ...

    async def estado_cambiado(self, incidencia: Incident) -> None: ...

    async def incidencia_disponible(self, incidencia: Incident) -> None: ...


class AvisosUsosPort(Protocol):
    """HU-AL-04: el uso del alumno lo terminó alguien más (o el sistema)."""

    async def uso_cerrado(self, uso: Usage, detalle: str) -> None: ...
