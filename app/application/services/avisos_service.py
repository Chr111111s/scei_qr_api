"""HU-AL-09, HU-ST-08 y HU-AL-04: a quién se avisa y qué dice cada notificación."""

from collections.abc import Awaitable, Callable

from app.domain.entities import Incident, Usage, User
from app.domain.enums import CierreUso, EstadoIncidencia, Rol, TipoIncidencia
from app.domain.ports.push import AvisoPush, AvisosIncidenciasPort, AvisosUsosPort
from app.domain.ports.repositories import UserRepository

# La solución puede ser larga: la notificación muestra solo el inicio.
MAX_SOLUCION_AVISO = 100

TIPOS = {
    TipoIncidencia.HARDWARE: "Hardware",
    TipoIncidencia.SOFTWARE: "Software",
    TipoIncidencia.RED: "Red",
    TipoIncidencia.PERIFERICOS: "Periféricos",
    TipoIncidencia.OTRO: "Otro",
}

Despacho = Callable[[list[AvisoPush]], Awaitable[None]]


def _lugar(incidencia: Incident) -> str:
    equipo = incidencia.equipo
    if equipo is None:
        return f"Equipo {incidencia.equipo_id}"
    laboratorio = (equipo.laboratorio or "").strip()
    return f"{equipo.codigo} · {laboratorio}" if laboratorio else equipo.codigo


def _recortar(texto: str, maximo: int) -> str:
    limpio = " ".join(texto.split())
    return limpio if len(limpio) <= maximo else limpio[: maximo - 1].rstrip() + "…"


def aviso_nueva(incidencia: Incident, tecnico: User) -> AvisoPush:
    """HU-ST-08: equipo y laboratorio, tipo y título."""
    return AvisoPush(
        token=tecnico.fcm_token or "",
        titulo=f"Nueva incidencia {incidencia.folio}",
        cuerpo=f"{_lugar(incidencia)} — {TIPOS[incidencia.tipo]}: {incidencia.titulo}",
        datos=_datos("incidencia", incidencia, tecnico),
    )


def aviso_disponible(incidencia: Incident, tecnico: User) -> AvisoPush:
    """HU-AD-03: su técnico fue dado de baja y volvió a Pendiente."""
    return AvisoPush(
        token=tecnico.fcm_token or "",
        titulo=f"Incidencia {incidencia.folio} disponible de nuevo",
        cuerpo=f"{_lugar(incidencia)} — {TIPOS[incidencia.tipo]}: {incidencia.titulo}",
        datos=_datos("incidencia", incidencia, tecnico),
    )


def aviso_estado(incidencia: Incident, alumno: User) -> AvisoPush | None:
    """HU-AL-09: solo "En atención" y "Resuelta"."""
    lugar = _lugar(incidencia)
    if incidencia.estado == EstadoIncidencia.EN_ATENCION:
        titulo = f"Tu reporte {incidencia.folio} está en atención"
        tecnico = incidencia.atendida_por
        cuerpo = f"{lugar} — Lo atiende {tecnico.full_name}" if tecnico else lugar
    elif incidencia.estado == EstadoIncidencia.RESUELTA:
        titulo = f"Tu reporte {incidencia.folio} fue resuelto"
        solucion = _recortar(incidencia.solucion or "", MAX_SOLUCION_AVISO)
        cuerpo = f"{lugar} — {solucion}" if solucion else lugar
    else:
        return None
    return AvisoPush(
        token=alumno.fcm_token or "",
        titulo=titulo,
        cuerpo=cuerpo,
        datos=_datos("reporte", incidencia, alumno),
    )


def aviso_uso_cerrado(uso: Usage, alumno: User, detalle: str) -> AvisoPush:
    """HU-AL-04: equipo, quién lo cerró y qué pasó."""
    equipo = uso.equipo.codigo if uso.equipo else f"Equipo {uso.equipo_id}"
    titulo = (
        f"Tu uso de {equipo} se cerró automáticamente"
        if uso.cierre == CierreUso.AUTOMATICO
        else f"Administración finalizó tu uso de {equipo}"
    )
    return AvisoPush(
        token=alumno.fcm_token or "",
        titulo=titulo,
        cuerpo=detalle,
        datos={"tipo": "uso", "usoId": str(uso.id), "usuarioId": str(alumno.id)},
    )


def _datos(tipo: str, incidencia: Incident, destinatario: User) -> dict[str, str]:
    return {
        "tipo": tipo,
        "incidenciaId": str(incidencia.id),
        "usuarioId": str(destinatario.id),
    }


class AvisosIncidencias(AvisosIncidenciasPort):
    def __init__(self, usuarios: UserRepository, despachar: Despacho) -> None:
        self.usuarios = usuarios
        self.despachar = despachar

    async def incidencia_nueva(self, incidencia: Incident) -> None:
        """Todos los técnicos activos con teléfono registrado."""
        tecnicos = await self.usuarios.find_all(rol=Rol.SOPORTE, activo=True, q=None)
        await self._enviar([aviso_nueva(incidencia, t) for t in tecnicos if t.fcm_token])

    async def incidencia_disponible(self, incidencia: Incident) -> None:
        """Igual que una nueva: todos los técnicos activos con teléfono registrado."""
        tecnicos = await self.usuarios.find_all(rol=Rol.SOPORTE, activo=True, q=None)
        await self._enviar([aviso_disponible(incidencia, t) for t in tecnicos if t.fcm_token])

    async def estado_cambiado(self, incidencia: Incident) -> None:
        """Solo el alumno que reportó."""
        alumno = await self.usuarios.find_by_id(incidencia.reportada_por_id)
        if alumno is None or not alumno.activo or not alumno.fcm_token:
            return
        aviso = aviso_estado(incidencia, alumno)
        await self._enviar([aviso] if aviso else [])

    async def _enviar(self, avisos: list[AvisoPush]) -> None:
        if avisos:
            await self.despachar(avisos)


class AvisosUsos(AvisosUsosPort):
    def __init__(self, usuarios: UserRepository, despachar: Despacho) -> None:
        self.usuarios = usuarios
        self.despachar = despachar

    async def uso_cerrado(self, uso: Usage, detalle: str) -> None:
        """Solo el alumno del uso, si sigue activo y registró su teléfono."""
        alumno = await self.usuarios.find_by_id(uso.alumno_id)
        if alumno is None or not alumno.activo or not alumno.fcm_token:
            return
        await self.despachar([aviso_uso_cerrado(uso, alumno, detalle)])
