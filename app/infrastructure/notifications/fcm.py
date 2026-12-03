import base64
import json
import logging
from collections.abc import Sequence
from typing import Any

from anyio import to_thread

from app.core.config import Settings
from app.domain.ports.push import AvisoPush, PushPort

logger = logging.getLogger(__name__)

# Canal de Android que crea la app (HU-AL-09 y HU-ST-08).
CANAL = "incidencias"


class FcmNotifier(PushPort):
    """Firebase Cloud Messaging. Sin credenciales queda apagado y no envía nada.

    Se habilita con ``FIREBASE_SERVICE_ACCOUNT`` (JSON en base64) y el paquete
    ``firebase-admin``. ``messaging`` se puede inyectar en las pruebas.
    """

    def __init__(self, settings: Settings, messaging: Any = None) -> None:
        self.settings = settings
        self._messaging = messaging
        self.enabled = messaging is not None

    def initialize(self) -> None:
        if self.enabled:
            return
        if not self.settings.firebase_service_account:
            logger.warning(
                "FIREBASE_SERVICE_ACCOUNT no configurado: notificaciones push deshabilitadas."
            )
            return
        try:
            import firebase_admin
            from firebase_admin import credentials, messaging

            service_account = json.loads(
                base64.b64decode(self.settings.firebase_service_account).decode("utf-8")
            )
            if not firebase_admin._apps:
                firebase_admin.initialize_app(credentials.Certificate(service_account))
            self._messaging = messaging
            self.enabled = True
            logger.info("Firebase Admin inicializado: push habilitado.")
        except Exception:
            logger.exception("Error inicializando Firebase Admin")

    def _mensaje(self, aviso: AvisoPush) -> Any:
        m = self._messaging
        return m.Message(
            token=aviso.token,
            notification=m.Notification(title=aviso.titulo, body=aviso.cuerpo),
            data=dict(aviso.datos),
            android=m.AndroidConfig(
                priority="high",
                notification=m.AndroidNotification(channel_id=CANAL),
            ),
        )

    def _vencido(self, error: Exception | None) -> bool:
        """El teléfono ya no tiene ese token (app desinstalada o token reemplazado)."""
        m = self._messaging
        tipos = tuple(
            t
            for t in (
                getattr(m, "UnregisteredError", None),
                getattr(m, "SenderIdMismatchError", None),
            )
            if isinstance(t, type)
        )
        return bool(tipos) and isinstance(error, tipos)

    async def enviar(self, avisos: Sequence[AvisoPush]) -> list[str]:
        if not self.enabled or not avisos:
            return []
        mensajes = [self._mensaje(a) for a in avisos]
        respuesta = await to_thread.run_sync(self._messaging.send_each, mensajes)
        vencidos = []
        for aviso, resultado in zip(avisos, respuesta.responses, strict=True):
            if resultado.success:
                continue
            if self._vencido(resultado.exception):
                vencidos.append(aviso.token)
            else:
                logger.warning("No se pudo enviar un push: %s", resultado.exception)
        return vencidos
