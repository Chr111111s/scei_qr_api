from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response

from app.api.deps import CurrentUser, get_exportacion_service, get_usos_service, require_roles
from app.api.schemas import IniciarUsoRequest
from app.api.serializers import usage_public
from app.application.services.exportacion_service import ExportacionService
from app.application.services.usos_service import UsosService
from app.domain.enums import Rol

router = APIRouter(prefix="/usos", tags=["usos"])
AlumnoUser = Annotated[CurrentUser, Depends(require_roles(Rol.ALUMNO))]
AdminUser = Annotated[CurrentUser, Depends(require_roles(Rol.ADMIN))]


@router.post("")
async def iniciar(
    body: IniciarUsoRequest,
    user: AlumnoUser,
    service: Annotated[UsosService, Depends(get_usos_service)],
) -> dict:
    usage = await service.iniciar(body.qr_token, user.user_id, body.idempotency_key)
    return usage_public(usage)


AlumnoOAdmin = Annotated[CurrentUser, Depends(require_roles(Rol.ALUMNO, Rol.ADMIN))]


@router.patch("/{usage_id}/finalizar")
async def finalizar(
    usage_id: int,
    user: AlumnoOAdmin,
    service: Annotated[UsosService, Depends(get_usos_service)],
) -> dict:
    """HU-AL-04: el alumno finaliza el suyo; el administrador, cualquiera que siga activo."""
    if user.role == Rol.ADMIN:
        usage = await service.finalizar_admin(usage_id, user.user_id)
        return usage_public(usage, include_alumno=True)
    usage = await service.finalizar(usage_id, user.user_id)
    return usage_public(usage)


@router.get("/mis-registros")
async def mis_registros(
    user: AlumnoUser,
    service: Annotated[UsosService, Depends(get_usos_service)],
    limit: int | None = Query(default=None, ge=1, le=100),
    antes_de_id: int | None = Query(default=None, alias="antesDeId", ge=1, le=2_147_483_647),
) -> list[dict]:
    """HU-AL-05: paginado opcional; sin parámetros devuelve la lista completa.

    `antesDeId` es el último registro recibido: la página siguiente continúa después de él
    aunque entretanto se hayan registrado usos nuevos.
    """
    usos = await service.mis_registros(user.user_id, limit=limit, antes_de_id=antes_de_id)
    return [usage_public(usage) for usage in usos]


MAX_ID = 2_147_483_647


@router.get("/historial")
async def historial(
    _: AdminUser,
    service: Annotated[UsosService, Depends(get_usos_service)],
    equipo_id: int | None = Query(default=None, alias="equipoId", ge=1, le=MAX_ID),
    alumno_id: int | None = Query(default=None, alias="alumnoId", ge=1, le=MAX_ID),
    alumno: str | None = Query(default=None, max_length=100),
    laboratorio: str | None = Query(default=None, max_length=200),
    desde: datetime | None = Query(default=None),
    hasta: datetime | None = Query(default=None),
    orden: Literal["inicio", "fin", "duracion", "equipo", "laboratorio", "alumno"] = Query(
        default="inicio"
    ),
    direccion: Literal["asc", "desc"] = Query(default="desc", alias="dir"),
    pagina: int = Query(default=1, ge=1, le=100_000),
    tamano: int = Query(default=20, ge=1, le=100),
) -> dict:
    """HU-AD-08: registros de uso con filtros, orden y páginas.

    `alumno` busca por nombre, usuario o matrícula. `desde` se incluye y `hasta` no:
    quien consulta envía los límites de su día local. Los usos en curso no tienen fin.
    """
    usos, total = await service.historial(
        equipo_id=equipo_id,
        alumno_id=alumno_id,
        alumno=alumno,
        laboratorio=laboratorio,
        desde=desde,
        hasta=hasta,
        orden=orden,
        descendente=direccion == "desc",
        pagina=pagina,
        tamano=tamano,
    )
    return {
        "items": [usage_public(usage, include_alumno=True) for usage in usos],
        "total": total,
        "pagina": pagina,
        "tamano": tamano,
    }


@router.get("/historial/exportar")
async def exportar_historial(
    usuario: AdminUser,
    service: Annotated[ExportacionService, Depends(get_exportacion_service)],
    formato: Literal["pdf", "csv", "xlsx"] = Query(),
    zona: int = Query(default=0, ge=-840, le=840),
    equipo_id: int | None = Query(default=None, alias="equipoId", ge=1, le=MAX_ID),
    alumno_id: int | None = Query(default=None, alias="alumnoId", ge=1, le=MAX_ID),
    alumno: str | None = Query(default=None, max_length=100),
    laboratorio: str | None = Query(default=None, max_length=200),
    desde: datetime | None = Query(default=None),
    hasta: datetime | None = Query(default=None),
    orden: Literal["inicio", "fin", "duracion", "equipo", "laboratorio", "alumno"] = Query(
        default="inicio"
    ),
    direccion: Literal["asc", "desc"] = Query(default="desc", alias="dir"),
) -> Response:
    """HU-AD-11: el historial filtrado completo (hasta 5000) en PDF o CSV.

    Mismos filtros y orden que `/usos/historial`. `zona` es el desfase en minutos de la
    hora local de quien exporta (por ejemplo, -360 para UTC-06:00).
    """
    contenido, nombre, tipo = await service.historial_uso(
        autor_id=usuario.user_id,
        formato=formato,
        zona_minutos=zona,
        equipo_id=equipo_id,
        alumno_id=alumno_id,
        alumno=alumno,
        laboratorio=laboratorio,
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
