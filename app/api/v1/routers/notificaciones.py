from typing import Annotated

from fastapi import APIRouter, Depends, Response, status

from app.api.deps import (
    CurrentUser,
    get_current_user,
    get_notificaciones_service,
)
from app.api.schemas import RegistrarTokenRequest
from app.application.services.notificaciones_service import NotificacionesService

router = APIRouter(prefix="/notificaciones", tags=["notificaciones"])
AuthenticatedUser = Annotated[CurrentUser, Depends(get_current_user)]


@router.post("/token", status_code=status.HTTP_201_CREATED)
async def registrar_token(
    body: RegistrarTokenRequest,
    user: AuthenticatedUser,
    service: Annotated[NotificacionesService, Depends(get_notificaciones_service)],
) -> dict[str, bool]:
    return await service.registrar_token(user.user_id, body.token)


@router.delete("/token", status_code=status.HTTP_204_NO_CONTENT)
async def quitar_token(
    user: AuthenticatedUser,
    service: Annotated[NotificacionesService, Depends(get_notificaciones_service)],
) -> Response:
    """HU-AL-09 y HU-ST-08: el teléfono deja de recibir avisos de esta cuenta."""
    await service.quitar_token(user.user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
