"""HU-AD-11: exportar a CSV o PDF lo que se ve filtrado en pantalla."""

from datetime import UTC, datetime, timedelta
from typing import Literal

from app.application.services.incidencias_service import IncidenciasService
from app.application.services.usos_service import UsosService
from app.domain.entities import Incident, TablaExportable
from app.domain.enums import EstadoIncidencia
from app.domain.exceptions import BadRequestError
from app.domain.ports.exports import TablaExporterPort
from app.domain.ports.repositories import EquipmentRepository, UserRepository

Formato = Literal["pdf", "csv", "xlsx"]

MAX_FILAS = 5000
HORAS_ATRASO = 24
HORAS_CRITICA = 72

_TIPOS = {
    "pdf": "application/pdf",
    "csv": "text/csv; charset=utf-8",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_ESTADOS = {
    EstadoIncidencia.PENDIENTE: "Pendiente",
    EstadoIncidencia.EN_ATENCION: "En atención",
    EstadoIncidencia.RESUELTA: "Resuelta",
}
_COLUMNAS_USO = {
    "inicio": "Inicio",
    "fin": "Fin",
    "duracion": "Duración",
    "equipo": "Equipo",
    "laboratorio": "Laboratorio",
    "alumno": "Alumno",
}
_COLUMNAS_INCIDENCIA = {
    "folio": "Folio",
    "equipo": "Equipo",
    "laboratorio": "Laboratorio",
    "alumno": "Alumno",
    "tecnico": "Técnico",
    "estado": "Estado",
    "reporte": "Reportada",
    "antiguedad": "Antigüedad",
}


class _Reloj:
    """Hora local de quien exporta, según el desfase que envía su teléfono."""

    def __init__(self, zona_minutos: int) -> None:
        self.desfase = timedelta(minutes=zona_minutos)
        signo = "-" if zona_minutos < 0 else "+"
        horas, minutos = divmod(abs(zona_minutos), 60)
        self.etiqueta = f"UTC{signo}{horas:02d}:{minutos:02d}"

    def local(self, utc: datetime) -> datetime:
        return utc.replace(tzinfo=None) + self.desfase

    def fecha(self, utc: datetime) -> str:
        return self.local(utc).strftime("%d/%m/%Y")

    def hora(self, utc: datetime) -> str:
        return self.local(utc).strftime("%H:%M")

    def fecha_hora(self, utc: datetime) -> str:
        return self.local(utc).strftime("%d/%m/%Y %H:%M")

    def dias(self, desde: datetime | None, hasta: datetime | None) -> str | None:
        """Días locales: `hasta` es el inicio del día siguiente al último."""
        if desde is None and hasta is None:
            return None
        ultimo = None if hasta is None else self.fecha(hasta - timedelta(microseconds=1))
        if desde is None:
            return f"Hasta el {ultimo}"
        if ultimo is None:
            return f"Desde el {self.fecha(desde)}"
        primero = self.fecha(desde)
        return primero if primero == ultimo else f"Del {primero} al {ultimo}"


def _utc(fecha: datetime | None) -> datetime | None:
    if fecha is None or fecha.tzinfo is None:
        return fecha
    try:
        return fecha.astimezone(UTC).replace(tzinfo=None)
    except OverflowError as exc:
        raise BadRequestError("El rango de fechas no es válido") from exc


def duracion_uso(total: timedelta) -> str:
    """Como en la app: "45 s", "12 min", "1 h 05 min"."""
    segundos = max(int(total.total_seconds()), 0)
    horas, resto = divmod(segundos, 3600)
    if horas:
        return f"{horas} h {resto // 60:02d} min"
    if segundos >= 60:
        return f"{segundos // 60} min"
    return f"{segundos} s"


def antiguedad(total: timedelta) -> str:
    """Como en la app: "45 min", "3 h", "2 d 4 h"."""
    minutos = max(int(total.total_seconds()) // 60, 0)
    if minutos < 60:
        return f"{minutos} min"
    horas = minutos // 60
    if horas < 24:
        return f"{horas} h"
    dias, horas = divmod(horas, 24)
    return f"{dias} d" if horas == 0 else f"{dias} d {horas} h"


def _orden(columnas: dict[str, str], orden: str, descendente: bool) -> str:
    sentido = "descendente" if descendente else "ascendente"
    return f"{columnas[orden]}, {sentido}"


class ExportacionService:
    def __init__(
        self,
        usos: UsosService,
        incidencias: IncidenciasService,
        equipos: EquipmentRepository,
        usuarios: UserRepository,
        exporter: TablaExporterPort,
    ) -> None:
        self.usos = usos
        self.incidencias = incidencias
        self.equipos = equipos
        self.usuarios = usuarios
        self.exporter = exporter

    @staticmethod
    def _ahora() -> datetime:
        return datetime.now(UTC).replace(tzinfo=None)

    async def _autor(self, usuario_id: int) -> str:
        usuario = await self.usuarios.find_by_id(usuario_id)
        return usuario.full_name if usuario else f"Usuario {usuario_id}"

    @staticmethod
    def _revisar(total: int) -> None:
        if total > MAX_FILAS:
            raise BadRequestError(
                f"Son demasiados registros ({total}). Acota los filtros para exportar "
                f"hasta {MAX_FILAS}."
            )

    def _archivo(
        self, tabla: TablaExportable, nombre: str, formato: Formato, reloj: _Reloj, ahora: datetime
    ) -> tuple[bytes, str, str]:
        generar = {"pdf": self.exporter.pdf, "csv": self.exporter.csv, "xlsx": self.exporter.xlsx}
        contenido = generar[formato](tabla)
        sello = reloj.local(ahora).strftime("%Y-%m-%d-%H%M")
        return contenido, f"{nombre}-{sello}.{formato}", _TIPOS[formato]

    async def historial_uso(
        self,
        *,
        autor_id: int,
        formato: Formato,
        zona_minutos: int = 0,
        equipo_id: int | None = None,
        alumno_id: int | None = None,
        alumno: str | None = None,
        laboratorio: str | None = None,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str = "inicio",
        descendente: bool = True,
    ) -> tuple[bytes, str, str]:
        """HU-AD-08 + HU-AD-11: el historial de uso filtrado, completo."""
        usos, total = await self.usos.historial(
            equipo_id=equipo_id,
            alumno_id=alumno_id,
            alumno=alumno,
            laboratorio=laboratorio,
            desde=desde,
            hasta=hasta,
            orden=orden,
            descendente=descendente,
            pagina=1,
            tamano=MAX_FILAS,
        )
        self._revisar(total)
        reloj = _Reloj(zona_minutos)
        ahora = self._ahora()

        filtros: list[tuple[str, str]] = []
        if laboratorio and laboratorio.strip():
            filtros.append(("Laboratorio", laboratorio.strip()))
        if equipo_id is not None:
            equipo = await self.equipos.find_by_id(equipo_id)
            filtros.append(
                (
                    "Equipo",
                    f"{equipo.codigo} ({equipo.nombre})" if equipo else f"Equipo {equipo_id}",
                )
            )
        if alumno_id is not None:
            persona = await self.usuarios.find_by_id(alumno_id)
            nombre = f"Alumno {alumno_id}"
            if persona:
                nombre = persona.full_name + (
                    f" ({persona.matricula})" if persona.matricula else ""
                )
            filtros.append(("Alumno", nombre))
        if alumno and alumno.strip():
            filtros.append(("Búsqueda de alumno", f'"{alumno.strip()}"'))
        if dias := reloj.dias(_utc(desde), _utc(hasta)):
            filtros.append(("Fecha de inicio", dias))

        filas = []
        for uso in usos:
            fin = "En curso"
            if uso.fin is not None:
                fin = reloj.hora(uso.fin)
                if reloj.fecha(uso.fin) != reloj.fecha(uso.inicio):
                    fin += f" ({reloj.fecha(uso.fin)})"
            filas.append(
                [
                    uso.equipo.codigo if uso.equipo else f"Equipo {uso.equipo_id}",
                    (uso.equipo.laboratorio if uso.equipo else None) or "—",
                    uso.alumno.full_name if uso.alumno else f"Alumno {uso.alumno_id}",
                    (uso.alumno.matricula if uso.alumno else None) or "—",
                    reloj.fecha(uso.inicio),
                    reloj.hora(uso.inicio),
                    fin,
                    "—" if uso.fin is None else duracion_uso(uso.fin - uso.inicio),
                ]
            )
        tabla = TablaExportable(
            titulo="Historial de uso de equipos",
            generado=f"{reloj.fecha_hora(ahora)} (hora local {reloj.etiqueta})",
            autor=await self._autor(autor_id),
            filtros=filtros,
            orden=_orden(_COLUMNAS_USO, orden, descendente),
            columnas=[
                "Equipo",
                "Laboratorio",
                "Alumno",
                "Matrícula",
                "Fecha",
                "Inicio",
                "Fin",
                "Duración",
            ],
            filas=filas,
            anchos=[1.3, 1.6, 2.2, 1.1, 1, 0.7, 1.2, 1],
        )
        return self._archivo(tabla, "historial-uso", formato, reloj, ahora)

    async def supervision(
        self,
        *,
        autor_id: int,
        formato: Formato,
        zona_minutos: int = 0,
        estado: EstadoIncidencia | None = None,
        laboratorio: str | None = None,
        tecnico_id: int | None = None,
        sin_asignar: bool = False,
        atrasadas: bool = False,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str | None = None,
        descendente: bool = False,
    ) -> tuple[bytes, str, str]:
        """HU-AD-09 + HU-AD-11: las incidencias supervisadas, completas."""
        incidencias, total = await self.incidencias.supervision(
            estado=estado,
            laboratorio=laboratorio,
            tecnico_id=tecnico_id,
            sin_asignar=sin_asignar,
            atrasadas=atrasadas,
            desde=desde,
            hasta=hasta,
            orden=orden,
            descendente=descendente,
            pagina=1,
            tamano=MAX_FILAS,
        )
        self._revisar(total)
        reloj = _Reloj(zona_minutos)
        ahora = self._ahora()

        filtros: list[tuple[str, str]] = []
        if estado is not None:
            filtros.append(("Estado", _ESTADOS[estado]))
        if laboratorio and laboratorio.strip():
            filtros.append(("Laboratorio", laboratorio.strip()))
        if tecnico_id is not None:
            tecnico = await self.usuarios.find_by_id(tecnico_id)
            nombre = f"Técnico {tecnico_id}"
            if tecnico:
                nombre = tecnico.full_name + ("" if tecnico.activo else " (baja)")
            filtros.append(("Técnico", nombre))
        if sin_asignar:
            filtros.append(("Técnico", "Sin asignar"))
        if atrasadas:
            filtros.append(("Solo atrasadas", f"Sí (abiertas con {HORAS_ATRASO} h o más)"))
        if dias := reloj.dias(_utc(desde), _utc(hasta)):
            filtros.append(("Fecha de reporte", dias))

        filas = [self._fila_incidencia(i, reloj, ahora) for i in incidencias]
        tabla = TablaExportable(
            titulo="Supervisión de incidencias",
            generado=f"{reloj.fecha_hora(ahora)} (hora local {reloj.etiqueta})",
            autor=await self._autor(autor_id),
            filtros=filtros,
            orden=(
                "Atrasadas primero (por defecto)"
                if orden is None
                else _orden(_COLUMNAS_INCIDENCIA, orden, descendente)
            ),
            columnas=[
                "Folio",
                "Equipo",
                "Laboratorio",
                "Alumno",
                "Matrícula",
                "Técnico",
                "Estado",
                "Reportada",
                "Antigüedad",
                "Descripción",
                "Solución",
            ],
            filas=filas,
            anchos=[1.2, 1.2, 1.5, 1.9, 1, 1.7, 1, 1.2, 1.4, 3, 3],
            solo_csv=2,
        )
        return self._archivo(tabla, "incidencias", formato, reloj, ahora)

    @staticmethod
    def _fila_incidencia(incidencia: Incident, reloj: _Reloj, ahora: datetime) -> list[str]:
        if incidencia.estado == EstadoIncidencia.RESUELTA:
            edad = (
                "—"
                if incidencia.resuelta_en is None
                else f"Resuelta en {antiguedad(incidencia.resuelta_en - incidencia.creada_en)}"
            )
        else:
            transcurrido = ahora - incidencia.creada_en
            edad = antiguedad(transcurrido)
            if transcurrido >= timedelta(hours=HORAS_CRITICA):
                edad += " · Crítica"
            elif transcurrido >= timedelta(hours=HORAS_ATRASO):
                edad += " · Atrasada"
        equipo = incidencia.equipo
        alumno = incidencia.reportada_por
        tecnico = incidencia.atendida_por
        return [
            incidencia.folio,
            equipo.codigo if equipo else f"Equipo {incidencia.equipo_id}",
            (equipo.laboratorio if equipo else None) or "—",
            alumno.full_name if alumno else f"Alumno {incidencia.reportada_por_id}",
            (alumno.matricula if alumno else None) or "—",
            (
                "Sin asignar"
                if incidencia.atendida_por_id is None
                else tecnico.full_name
                if tecnico
                else f"Técnico {incidencia.atendida_por_id}"
            ),
            _ESTADOS[incidencia.estado],
            reloj.fecha_hora(incidencia.creada_en),
            edad,
            incidencia.descripcion,
            incidencia.solucion or "",
        ]
