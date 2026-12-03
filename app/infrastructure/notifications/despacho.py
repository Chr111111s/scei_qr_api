"""Envía los avisos sin hacer esperar a quien provocó el cambio."""

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence

from app.domain.ports.push import AvisoPush, PushPort

logger = logging.getLogger(__name__)

Limpiar = Callable[[Sequence[str]], Awaitable[None]]


class DespachoPush:
    """Con `en_segundo_plano`, la respuesta HTTP no espera a Firebase.

    Un fallo al enviar nunca rompe el cambio que ya se guardó: solo se registra.
    Los tokens vencidos se borran con `limpiar`.
    """

    def __init__(self, push: PushPort, limpiar: Limpiar, *, en_segundo_plano: bool = True):
        self.push = push
        self.limpiar = limpiar
        self.en_segundo_plano = en_segundo_plano
        self._pendientes: set[asyncio.Task[None]] = set()

    async def __call__(self, avisos: list[AvisoPush]) -> None:
        if not self.en_segundo_plano:
            await self._enviar(avisos)
            return
        tarea = asyncio.create_task(self._enviar(avisos))
        # Se guarda la referencia para que la tarea no se pierda antes de terminar.
        self._pendientes.add(tarea)
        tarea.add_done_callback(self._pendientes.discard)

    async def _enviar(self, avisos: list[AvisoPush]) -> None:
        try:
            vencidos = await self.push.enviar(avisos)
            if vencidos:
                await self.limpiar(vencidos)
        except Exception:
            logger.exception("Error enviando notificaciones push")
