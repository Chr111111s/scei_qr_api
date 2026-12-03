from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, File, Form, Path, Query, Response, UploadFile
from fastapi.responses import FileResponse

from app.api.deps import (
    CurrentUser,
    get_current_user,
    get_exportacion_service,
    get_incidencias_service,
    require_roles,
)
from app.api.schemas import AgregarNotaRequest, CambiarEstadoRequest, RegistrarSolucionRequest
from app.api.serializers import equipment_public, incident_detail, incident_public
from app.application.services.exportacion_service import ExportacionService
from app.application.services.incidencias_service import IncidenciasService
from app.domain.enums import EstadoIncidencia, Rol
from app.domain.exceptions import BadRequestError

router = APIRouter(prefix="/incidencias", tags=["incidencias"])
AlumnoUser = Annotated[CurrentUser, Depends(require_roles(Rol.ALUMNO))]
SupportUser = Annotated[CurrentUser, Depends(require_roles(Rol.SOPORTE))]
SupportOrAdminUser = Annotated[CurrentUser, Depends(require_roles(Rol.SOPORTE, Rol.ADMIN))]
AuthenticatedUser = Annotated[CurrentUser, Depends(get_current_user)]
AdminUser = Annotated[CurrentUser, Depends(require_roles(Rol.ADMIN))]

_MAX_READ_BYTES = 5 * 1024 * 1024 + 1
_MAX_ID = 2_147_483_647


@router.post("")
async def crear(
    user: AlumnoUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
    equipo_id: Annotated[str, Form(alias="equipoId")],
    descripcion: Annotated[str, Form()],
    tipo: Annotated[str | None, Form()] = None,
    titulo: Annotated[str | None, Form()] = None,
    idempotency_key: Annotated[str | None, Form(alias="idempotencyKey")] = None,
    foto: Annotated[UploadFile | None, File()] = None,
) -> dict:
    try:
        parsed_equipment_id = int(equipo_id)
    except ValueError as exc:
        raise BadRequestError("equipoId inválido") from exc
    if not 1 <= parsed_equipment_id <= _MAX_ID:
        raise BadRequestError("equipoId inválido")

    incident = await service.crear(
        equipo_id=parsed_equipment_id,
        tipo=tipo,
        titulo=titulo,
        descripcion=descripcion,
        reportada_por_id=user.user_id,
        idempotency_key=idempotency_key,
        foto=await foto.read(_MAX_READ_BYTES) if foto is not None else None,
    )
    return incident_public(incident)


@router.get("/mis-reportes")
async def mis_reportes(
    user: AlumnoUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> list[dict]:
    incidents = await service.mis_reportes(user.user_id)
    return [incident_public(incident) for incident in incidents]


@router.get("")
async def listar(
    user: SupportOrAdminUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
    estado: EstadoIncidencia | None = Query(default=None),
    equipo_id: str | None = Query(default=None, alias="equipoId"),
    laboratorio: str | None = Query(default=None, max_length=200),
    desde: datetime | None = Query(default=None),
    hasta: datetime | None = Query(default=None),
    asignadas: Literal["mias"] | None = Query(default=None),
    abiertas: bool = Query(default=False),
    fecha_de: Literal["reporte", "resolucion"] = Query(default="reporte", alias="fechaDe"),
    q: str | None = Query(default=None, max_length=100),
) -> list[dict]:
    """HU-ST-02: pendientes primero, de la más antigua a la más reciente.

    `desde` se incluye y `hasta` no: quien consulta envía los límites de su día local.
    `asignadas=mias` (HU-ST-04) usa la sesión, no un id enviado por el cliente.
    HU-ST-07: `fechaDe=resolucion` filtra y ordena por la fecha de resolución, de la más
    reciente a la más antigua; `q` busca por folio o por el código o nombre del equipo.
    """
    parsed_equipment_id: int | None = None
    if equipo_id:
        try:
            parsed_equipment_id = int(equipo_id)
        except ValueError as exc:
            raise BadRequestError("equipoId inválido") from exc
    incidents = await service.find_all(
        estado=estado,
        equipo_id=parsed_equipment_id,
        laboratorio=laboratorio,
        desde=desde,
        hasta=hasta,
        tecnico_id=user.user_id if asignadas == "mias" else None,
        abiertas=abiertas,
        por_resolucion=fecha_de == "resolucion",
        busqueda=q,
    )
    return [incident_public(incident) for incident in incidents]


@router.get("/supervision")
async def supervision(
    _: AdminUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
    estado: EstadoIncidencia | None = Query(default=None),
    laboratorio: str | None = Query(default=None, max_length=200),
    tecnico_id: int | None = Query(default=None, alias="tecnicoId", ge=1, le=_MAX_ID),
    sin_asignar: bool = Query(default=False, alias="sinAsignar"),
    atrasadas: bool = Query(default=False),
    desde: datetime | None = Query(default=None),
    hasta: datetime | None = Query(default=None),
    orden: Literal[
        "folio", "equipo", "laboratorio", "alumno", "tecnico", "estado", "reporte", "antiguedad"
    ]
    | None = Query(default=None),
    direccion: Literal["asc", "desc"] = Query(default="asc", alias="dir"),
    pagina: int = Query(default=1, ge=1, le=100_000),
    tamano: int = Query(default=20, ge=1, le=100),
) -> dict:
    """HU-AD-09: todas las incidencias con filtros, orden y páginas.

    Sin `orden`: pendientes y en atención de la más antigua a la más reciente, luego las
    resueltas de la más reciente. `atrasadas` deja las abiertas con más de 24 h desde el
    reporte. `desde` se incluye y `hasta` no, sobre la fecha de reporte.
    """
    incidencias, total = await service.supervision(
        estado=estado,
        laboratorio=laboratorio,
        tecnico_id=tecnico_id,
        sin_asignar=sin_asignar,
        atrasadas=atrasadas,
        desde=desde,
        hasta=hasta,
        orden=orden,
        descendente=direccion == "desc",
        pagina=pagina,
        tamano=tamano,
    )
    items = []
    for incidencia in incidencias:
        item = incident_public(incidencia)
        # El administrador identifica al alumno por su matrícula.
        if item["reportadaPor"] is not None and incidencia.reportada_por is not None:
            item["reportadaPor"]["matricula"] = incidencia.reportada_por.matricula
        items.append(item)
    return {"items": items, "total": total, "pagina": pagina, "tamano": tamano}


@router.get("/supervision/exportar")
async def exportar_supervision(
    usuario: AdminUser,
    service: Annotated[ExportacionService, Depends(get_exportacion_service)],
    formato: Literal["pdf", "csv", "xlsx"] = Query(),
    zona: int = Query(default=0, ge=-840, le=840),
    estado: EstadoIncidencia | None = Query(default=None),
    laboratorio: str | None = Query(default=None, max_length=200),
    tecnico_id: int | None = Query(default=None, alias="tecnicoId", ge=1, le=_MAX_ID),
    sin_asignar: bool = Query(default=False, alias="sinAsignar"),
    atrasadas: bool = Query(default=False),
    desde: datetime | None = Query(default=None),
    hasta: datetime | None = Query(default=None),
    orden: Literal[
        "folio", "equipo", "laboratorio", "alumno", "tecnico", "estado", "reporte", "antiguedad"
    ]
    | None = Query(default=None),
    direccion: Literal["asc", "desc"] = Query(default="asc", alias="dir"),
) -> Response:
    """HU-AD-11: las incidencias supervisadas completas (hasta 5000) en PDF o CSV.

    Mismos filtros y orden que `/incidencias/supervision`. `zona` es el desfase en minutos
    de la hora local de quien exporta.
    """
    contenido, nombre, tipo = await service.supervision(
        autor_id=usuario.user_id,
        formato=formato,
        zona_minutos=zona,
        estado=estado,
        laboratorio=laboratorio,
        tecnico_id=tecnico_id,
        sin_asignar=sin_asignar,
        atrasadas=atrasadas,
        desde=desde,
        hasta=hasta,
        orden=orden,
        descendente=direccion == "desc",
    )
    return Response(
        content=contenido,
        media_type=tipo,
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{nombre}"',
        },
    )


@router.get("/qr/{qr_token}")
async def por_qr(
    qr_token: str,
    _: SupportUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> dict:
    """HU-ST-09: el equipo escaneado y sus incidencias abiertas, pendientes primero."""
    equipo, incidencias = await service.por_qr(qr_token)
    return {
        "equipo": equipment_public(equipo),
        "incidencias": [incident_public(incident) for incident in incidencias],
    }


@router.get("/laboratorios")
async def laboratorios(
    _: SupportOrAdminUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> list[str]:
    return await service.laboratorios()


@router.get("/historial")
async def historial(
    _: SupportOrAdminUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
    estado: str | None = Query(default=None),
    tecnico_id: str | None = Query(default=None, alias="tecnicoId"),
) -> list[dict]:
    estado_filter: EstadoIncidencia | None = None
    if estado:
        try:
            estado_filter = EstadoIncidencia(estado)
        except ValueError:
            estado_filter = None

    tecnico_filter: int | None = None
    if tecnico_id:
        try:
            tecnico_filter = int(tecnico_id)
        except ValueError as exc:
            raise BadRequestError("tecnicoId inválido") from exc

    incidents = await service.historial(estado=estado_filter, tecnico_id=tecnico_filter)
    return [incident_public(incident) for incident in incidents]


@router.get("/{incident_id}")
async def detalle(
    incident_id: Annotated[int, Path(ge=1, le=_MAX_ID)],
    user: AuthenticatedUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> dict:
    incident, cambios, notas = await service.detalle(
        incident_id, user_id=user.user_id, rol=user.role
    )
    return incident_detail(incident, cambios, notas)


@router.get("/{incident_id}/foto", response_class=FileResponse)
async def foto_de_incidencia(
    incident_id: Annotated[int, Path(ge=1, le=_MAX_ID)],
    user: AuthenticatedUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> FileResponse:
    ruta = await service.foto(incident_id, user_id=user.user_id, rol=user.role)
    return FileResponse(
        ruta,
        headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.patch("/{incident_id}/tomar")
async def tomar(
    incident_id: int,
    user: SupportUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> dict:
    return incident_public(await service.tomar(incident_id, user.user_id))


@router.patch("/{incident_id}/estado")
async def cambiar_estado(
    incident_id: int,
    body: CambiarEstadoRequest,
    user: SupportUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> dict:
    return incident_public(await service.cambiar_estado(incident_id, body.estado, user.user_id))


@router.patch("/{incident_id}/solucion")
async def registrar_solucion(
    incident_id: int,
    body: RegistrarSolucionRequest,
    user: SupportUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> dict:
    incident = await service.registrar_solucion(incident_id, body.solucion, user.user_id)
    return incident_public(incident)


@router.post("/{incident_id}/notas")
async def agregar_nota(
    incident_id: Annotated[int, Path(ge=1, le=_MAX_ID)],
    body: AgregarNotaRequest,
    user: SupportUser,
    service: Annotated[IncidenciasService, Depends(get_incidencias_service)],
) -> dict:
    """HU-ST-06: responde el detalle completo para mostrar la nota en su lugar."""
    await service.agregar_nota(
        incident_id, body.texto, autor_id=user.user_id, idempotency_key=body.idempotency_key
    )
    incident, cambios, notas = await service.detalle(
        incident_id, user_id=user.user_id, rol=user.role
    )
    return incident_detail(incident, cambios, notas)
