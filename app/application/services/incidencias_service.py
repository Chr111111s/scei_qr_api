import logging
import re
from datetime import UTC, datetime
from pathlib import Path

from app.domain.entities import Equipment, Incident, IncidentChange, IncidentNote
from app.domain.enums import EstadoIncidencia, Rol, TipoIncidencia
from app.domain.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from app.domain.ports.push import AvisosIncidenciasPort
from app.domain.ports.repositories import EquipmentRepository, IncidentRepository
from app.domain.ports.storage import StoragePort
from app.domain.rules import estados_permitidos

MAX_DESCRIPCION = 500
MAX_SOLUCION = 2000
MAX_NOTA = 1000
MAX_CLAVE = 128
MAX_BUSQUEDA = 100
MAX_ID = 2_147_483_647
# HU-AD-09: una incidencia abierta se considera atrasada pasado este tiempo.
HORAS_ATRASO = 24
logger = logging.getLogger(__name__)

# INC-2026-0005, 0005 o 5.
_FOLIO = re.compile(r"(?:INC-(\d{4})-)?0*(\d{1,10})", re.IGNORECASE)


class IncidenciasService:
    def __init__(
        self,
        incidencias: IncidentRepository,
        equipos: EquipmentRepository,
        storage: StoragePort,
        avisos: AvisosIncidenciasPort | None = None,
    ) -> None:
        self.incidencias = incidencias
        self.equipos = equipos
        self.storage = storage
        self.avisos = avisos

    async def _avisar(self, incidencia: Incident, *, nueva: bool) -> None:
        """HU-AL-09 y HU-ST-08. Avisar nunca hace fallar lo que ya se guardó."""
        if self.avisos is None:
            return
        try:
            if nueva:
                await self.avisos.incidencia_nueva(incidencia)
            else:
                await self.avisos.estado_cambiado(incidencia)
        except Exception:
            logger.exception("No se pudo preparar el aviso de la incidencia %s", incidencia.id)

    async def crear(
        self,
        *,
        equipo_id: int,
        descripcion: str,
        reportada_por_id: int,
        tipo: str | None = None,
        titulo: str | None = None,
        idempotency_key: str | None = None,
        foto: bytes | None = None,
    ) -> Incident:
        """HU-AL-06. La foto se guarda al final para no dejar archivos de reportes rechazados."""
        tipo_valido, titulo_valido = self._tipo_y_titulo(tipo, titulo)
        texto = self._texto(descripcion, "La descripción")
        if len(texto) > MAX_DESCRIPCION:
            raise BadRequestError(f"La descripción admite hasta {MAX_DESCRIPCION} caracteres")
        clave = (idempotency_key or "").strip() or None
        if clave is not None and (len(clave) > MAX_CLAVE or "\x00" in clave):
            raise BadRequestError("idempotencyKey inválida")

        # Un reintento devuelve el reporte ya creado, aunque el equipo se diera de baja después.
        if clave is not None:
            existente = await self.incidencias.find_by_idempotency_key(reportada_por_id, clave)
            if existente is not None:
                return existente

        equipo = await self.equipos.find_by_id(equipo_id)
        if equipo is None or not equipo.activo:
            raise NotFoundError("El equipo no existe o está dado de baja")

        foto_url = await self.storage.save_incident_photo(foto) if foto is not None else None
        try:
            creada = await self.incidencias.create(
                equipo_id=equipo_id,
                reportada_por_id=reportada_por_id,
                tipo=tipo_valido,
                titulo=titulo_valido,
                descripcion=texto,
                foto_url=foto_url,
                idempotency_key=clave,
            )
        except Exception as exc:
            # Sin reporte no debe quedar la foto.
            if foto_url is not None:
                await self.storage.delete_photo(foto_url)
            # Un reintento simultáneo con la misma clave se guardó primero.
            if isinstance(exc, ConflictError) and clave is not None:
                existente = await self.incidencias.find_by_idempotency_key(reportada_por_id, clave)
                if existente is not None:
                    return existente
            raise
        # Solo la primera vez: los reintentos devuelven el reporte sin volver a avisar.
        await self._avisar(creada, nueva=True)
        return creada

    async def foto(self, incident_id: int, *, user_id: int, rol: Rol) -> Path:
        """HU-AL-08: la foto solo la ven quien reportó, soporte y administración."""
        incidencia = await self._visible(incident_id, user_id=user_id, rol=rol)
        ruta = self.storage.photo_path(incidencia.foto_url) if incidencia.foto_url else None
        if ruta is None:
            raise NotFoundError("El reporte no tiene foto")
        return ruta

    @staticmethod
    def _texto(valor: str | None, campo: str) -> str:
        texto = (valor or "").strip()
        if not texto or "\x00" in texto:
            raise BadRequestError(f"{campo} es un campo obligatorio")
        return texto

    @classmethod
    def _tipo_y_titulo(cls, tipo: str | None, titulo: str | None) -> tuple[TipoIncidencia, str]:
        if tipo is None:
            # Clientes anteriores a HU-AL-06 solo envían el título.
            if titulo is None:
                raise BadRequestError("El tipo de problema es un campo obligatorio")
            return TipoIncidencia.OTRO, cls._texto(titulo, "El título")
        try:
            valido = TipoIncidencia(tipo.strip().upper())
        except ValueError as exc:
            raise BadRequestError("Tipo de problema inválido") from exc
        if titulo is not None and titulo.strip():
            return valido, cls._texto(titulo, "El título")
        etiquetas = {TipoIncidencia.PERIFERICOS: "Periféricos"}
        return valido, etiquetas.get(valido, valido.value.capitalize())

    async def detalle(
        self, incident_id: int, *, user_id: int, rol: Rol
    ) -> tuple[Incident, list[IncidentChange], list[IncidentNote]]:
        """HU-AL-07 y HU-ST-06: el reporte con su historial de estados y sus notas."""
        incidencia = await self._visible(incident_id, user_id=user_id, rol=rol)
        return (
            incidencia,
            await self.incidencias.list_changes(incident_id),
            await self.incidencias.list_notes(incident_id),
        )

    async def agregar_nota(
        self,
        incident_id: int,
        texto: str,
        *,
        autor_id: int,
        idempotency_key: str | None = None,
    ) -> IncidentNote:
        """HU-ST-06: después de resolverla, lo nuevo se agrega como nota.

        La solución no cambia. Repetir el envío con la misma clave devuelve la nota ya
        guardada: quien perdió la respuesta no debe duplicarla.
        """
        nota = (texto or "").strip()
        if not nota or "\x00" in nota:
            raise BadRequestError("La nota es obligatoria")
        if len(nota) > MAX_NOTA:
            raise BadRequestError(f"La nota admite hasta {MAX_NOTA} caracteres")
        clave = (idempotency_key or "").strip() or None
        if clave is not None and (len(clave) > MAX_CLAVE or "\x00" in clave):
            raise BadRequestError("idempotencyKey inválida")

        # Una resuelta ya no cambia de estado: basta revisarlo antes de guardar.
        incidencia = await self.find_one(incident_id)
        if incidencia.estado != EstadoIncidencia.RESUELTA:
            raise ConflictError("Solo se pueden agregar notas a incidencias resueltas")
        try:
            return await self.incidencias.add_note(
                incident_id, autor_id=autor_id, texto=nota, idempotency_key=clave
            )
        except ConflictError:
            # La clave ya se usó: es un reintento y se devuelve la nota guardada.
            if clave is not None:
                existente = await self.incidencias.find_note_by_key(incident_id, autor_id, clave)
                if existente is not None:
                    return existente
            raise

    async def _visible(self, incident_id: int, *, user_id: int, rol: Rol) -> Incident:
        incidencia = await self.find_one(incident_id)
        if rol == Rol.ALUMNO and incidencia.reportada_por_id != user_id:
            raise ForbiddenError("No puede consultar este reporte")
        return incidencia

    async def mis_reportes(self, user_id: int) -> list[Incident]:
        return await self.incidencias.list_by_reporter(user_id)

    async def find_all(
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
        busqueda: str | None = None,
    ) -> list[Incident]:
        texto = (busqueda or "").strip() or None
        if texto is not None and (len(texto) > MAX_BUSQUEDA or "\x00" in texto):
            raise BadRequestError("Búsqueda inválida")
        folio: tuple[int, int | None] | None = None
        if texto is not None and (coincide := _FOLIO.fullmatch(texto)):
            numero = int(coincide.group(2))
            if 1 <= numero <= MAX_ID:
                anio = coincide.group(1)
                folio = (numero, int(anio) if anio else None)
        nombre = (laboratorio or "").strip() or None
        if nombre is not None and "\x00" in nombre:
            raise BadRequestError("laboratorio inválido")
        inicio, fin = self._utc(desde), self._utc(hasta)
        if inicio is not None and fin is not None and inicio >= fin:
            raise BadRequestError("El rango de fechas no es válido")
        return await self.incidencias.list_filtered(
            estado=estado,
            equipo_id=equipo_id,
            laboratorio=nombre,
            desde=inicio,
            hasta=fin,
            tecnico_id=tecnico_id,
            abiertas=abiertas,
            por_resolucion=por_resolucion,
            folio=folio,
            texto=texto,
        )

    async def supervision(
        self,
        *,
        estado: EstadoIncidencia | None = None,
        laboratorio: str | None = None,
        tecnico_id: int | None = None,
        sin_asignar: bool = False,
        atrasadas: bool = False,
        desde: datetime | None = None,
        hasta: datetime | None = None,
        orden: str | None = None,
        descendente: bool = False,
        pagina: int = 1,
        tamano: int = 20,
    ) -> tuple[list[Incident], int]:
        """HU-AD-09: incidencias para el administrador, por páginas."""
        if tecnico_id is not None and sin_asignar:
            raise BadRequestError("Elige un técnico o sin asignar, no ambos")
        nombre = (laboratorio or "").strip() or None
        if nombre is not None and "\x00" in nombre:
            raise BadRequestError("laboratorio inválido")
        inicio, fin = self._utc(desde), self._utc(hasta)
        if inicio is not None and fin is not None and inicio >= fin:
            raise BadRequestError("El rango de fechas no es válido")
        return await self.incidencias.list_supervision(
            estado=estado,
            laboratorio=nombre,
            tecnico_id=tecnico_id,
            sin_asignar=sin_asignar,
            horas_atraso=HORAS_ATRASO if atrasadas else None,
            desde=inicio,
            hasta=fin,
            orden=orden,
            descendente=descendente,
            limit=tamano,
            offset=(pagina - 1) * tamano,
        )

    async def por_qr(self, qr_token: str) -> tuple[Equipment, list[Incident]]:
        """HU-ST-09: el equipo escaneado y sus incidencias abiertas."""
        token = qr_token.strip()
        equipo = (
            await self.equipos.find_by_qr_token(token)
            if token and len(token) <= MAX_CLAVE and "\x00" not in token
            else None
        )
        if equipo is None or not equipo.activo:
            raise NotFoundError("QR no válido o equipo inactivo")
        abiertas = await self.incidencias.list_filtered(
            estado=None, equipo_id=equipo.id, abiertas=True
        )
        return equipo, abiertas

    async def laboratorios(self) -> list[str]:
        return await self.incidencias.list_laboratories()

    @staticmethod
    def _utc(fecha: datetime | None) -> datetime | None:
        """La base guarda UTC sin zona; una fecha sin zona ya se considera UTC."""
        if fecha is None or fecha.tzinfo is None:
            return fecha
        try:
            return fecha.astimezone(UTC).replace(tzinfo=None)
        except OverflowError as exc:
            raise BadRequestError("El rango de fechas no es válido") from exc

    async def find_one(self, incident_id: int) -> Incident:
        incidencia = await self.incidencias.find_by_id(incident_id)
        if incidencia is None:
            raise NotFoundError(f"Incidencia {incident_id} no encontrada")
        return incidencia

    async def tomar(self, incident_id: int, tecnico_id: int) -> Incident:
        """HU-ST-04: asigna la incidencia a un solo técnico.

        Repetirla es correcto: quien perdió la respuesta no debe creer que la tomó otro.
        """
        await self.find_one(incident_id)
        tomada = await self.incidencias.take(incident_id, tecnico_id)
        actual = await self.find_one(incident_id)
        if not tomada and not self._es_de(actual, tecnico_id):
            raise ConflictError(self._motivo_no_disponible(actual))
        if tomada:
            await self._avisar(actual, nueva=False)
        return actual

    @staticmethod
    def _es_de(incidencia: Incident, tecnico_id: int) -> bool:
        return (
            incidencia.estado == EstadoIncidencia.EN_ATENCION
            and incidencia.atendida_por_id == tecnico_id
        )

    @staticmethod
    def _motivo_no_disponible(incidencia: Incident) -> str:
        if incidencia.estado == EstadoIncidencia.RESUELTA:
            return "La incidencia ya fue resuelta"
        if incidencia.atendida_por is not None:
            return f"La incidencia ya la tomó {incidencia.atendida_por.full_name}"
        return "La incidencia cambió de estado. Actualice e inténtelo de nuevo"

    async def cambiar_estado(
        self, incident_id: int, estado: EstadoIncidencia, autor_id: int
    ) -> Incident:
        incidencia = await self.find_one(incident_id)
        permitidas = estados_permitidos(incidencia.estado)
        if estado not in permitidas:
            validas = ", ".join(item.value for item in permitidas) or "ninguno (resuelta)"
            raise ConflictError(
                f"Transición no permitida: {incidencia.estado.value} → {estado.value}. "
                f"Estados válidos desde aquí: {validas}"
            )
        if estado == EstadoIncidencia.RESUELTA:
            # HU-ST-06: resolverla exige la solución.
            raise BadRequestError("Para marcarla como resuelta registra la solución aplicada")
        cambiada = await self.incidencias.change_state(
            incident_id, anterior=incidencia.estado, nuevo=estado, autor_id=autor_id
        )
        if not cambiada:
            raise ConflictError("La incidencia cambió de estado. Actualice e inténtelo de nuevo")
        actual = await self.find_one(incident_id)
        await self._avisar(actual, nueva=False)
        return actual

    async def registrar_solucion(
        self, incident_id: int, solucion: str, tecnico_id: int
    ) -> Incident:
        """HU-ST-05 y HU-ST-06: solo el técnico asignado la resuelve, con la solución.

        Repetirla con la misma solución es correcto: quien perdió la respuesta no debe
        creer que falló.
        """
        texto = (solucion or "").strip()
        if not texto or "\x00" in texto:
            raise BadRequestError("La solución es obligatoria")
        if len(texto) > MAX_SOLUCION:
            raise BadRequestError(f"La solución admite hasta {MAX_SOLUCION} caracteres")

        incidencia = await self.find_one(incident_id)
        if self._ya_resuelta(incidencia, tecnico_id, texto):
            return incidencia
        self._validar_resolucion(incidencia, tecnico_id)
        resuelta = await self.incidencias.add_solution(
            incident_id, texto, tecnico_id=tecnico_id, autor_id=tecnico_id
        )
        actual = await self.find_one(incident_id)
        if not resuelta and not self._ya_resuelta(actual, tecnico_id, texto):
            # Otro cambio se adelantó: se explica cómo quedó.
            self._validar_resolucion(actual, tecnico_id)
            raise ConflictError("La incidencia cambió de estado. Actualice e inténtelo de nuevo")
        if resuelta:
            await self._avisar(actual, nueva=False)
        return actual

    @staticmethod
    def _ya_resuelta(incidencia: Incident, tecnico_id: int, texto: str) -> bool:
        return (
            incidencia.estado == EstadoIncidencia.RESUELTA
            and incidencia.atendida_por_id == tecnico_id
            and incidencia.solucion == texto
        )

    @staticmethod
    def _validar_resolucion(incidencia: Incident, tecnico_id: int) -> None:
        if incidencia.estado == EstadoIncidencia.RESUELTA:
            raise ConflictError("La incidencia ya fue resuelta")
        if incidencia.estado == EstadoIncidencia.PENDIENTE:
            raise ConflictError("Toma la incidencia antes de resolverla")
        if incidencia.atendida_por_id is None:
            raise ConflictError("Nadie atiende la incidencia. Tómala antes de resolverla")
        if incidencia.atendida_por_id != tecnico_id:
            raise ForbiddenError("Solo el técnico asignado puede resolver la incidencia")

    async def historial(
        self, *, estado: EstadoIncidencia | None, tecnico_id: int | None
    ) -> list[Incident]:
        return await self.incidencias.list_history(estado=estado, tecnico_id=tecnico_id)
