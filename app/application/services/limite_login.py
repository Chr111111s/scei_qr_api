"""Límite de intentos fallidos de inicio de sesión (HU-AL-01, HU-ST-01, HU-AD-01).

Se cuentan los fallos por cuenta escrita (usuario o matrícula, sin mayúsculas ni espacios), no por
IP: en un laboratorio todos salen con la misma IP. También se cuentan las cuentas que no existen,
para que el bloqueo no revele cuáles existen.

El conteo vive en la memoria del proceso (la API corre con un solo proceso de uvicorn): al
reiniciar el servidor vuelve a cero.
"""

import math
import time
from collections.abc import Callable
from dataclasses import dataclass

from app.domain.exceptions import TooManyRequestsError

# Por encima de esta cantidad de cuentas registradas se descartan las que ya no cuentan.
_LIMPIAR_DESDE = 10_000


@dataclass
class _Registro:
    inicio: float
    fallos: int = 0
    bloqueado_hasta: float = 0.0


def mensaje_bloqueo(segundos: int) -> str:
    minutos = max(1, math.ceil(segundos / 60))
    plural = "minuto" if minutos == 1 else "minutos"
    return f"Demasiados intentos fallidos. Espera {minutos} {plural} e inténtalo de nuevo."


class LimiteIntentosLogin:
    def __init__(
        self,
        max_intentos: int,
        bloqueo_segundos: int,
        reloj: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_intentos = max_intentos
        self.bloqueo_segundos = bloqueo_segundos
        self._reloj = reloj
        self._cuentas: dict[str, _Registro] = {}

    @staticmethod
    def _clave(cuenta: str) -> str:
        return cuenta.strip().lower()

    def _rechazar(self, hasta: float, ahora: float) -> TooManyRequestsError:
        espera = max(1, math.ceil(hasta - ahora))
        return TooManyRequestsError(mensaje_bloqueo(espera), retry_after=espera)

    def intentar(self, cuenta: str) -> None:
        """Cuenta el intento antes de revisar la contraseña; si la cuenta está bloqueada, lo
        rechaza aunque la contraseña sea correcta.

        Se cuenta antes (sin esperas de por medio) para que muchos intentos al mismo tiempo no
        se cuelen antes de que se registren sus fallos.
        """
        ahora = self._reloj()
        clave = self._clave(cuenta)
        registro = self._cuentas.get(clave)
        if registro is not None and registro.bloqueado_hasta > ahora:
            raise self._rechazar(registro.bloqueado_hasta, ahora)
        if registro is None or ahora - registro.inicio >= self.bloqueo_segundos:
            if len(self._cuentas) >= _LIMPIAR_DESDE:
                self._limpiar(ahora)
            registro = self._cuentas[clave] = _Registro(inicio=ahora)
        registro.fallos += 1

    def fallo(self, cuenta: str) -> None:
        """La contraseña no sirvió: con este se llega al límite, se bloquea desde ya."""
        ahora = self._reloj()
        registro = self._cuentas.get(self._clave(cuenta))
        if registro is not None and registro.fallos >= self.max_intentos:
            registro.bloqueado_hasta = ahora + self.bloqueo_segundos
            raise self._rechazar(registro.bloqueado_hasta, ahora)

    def exito(self, cuenta: str) -> None:
        self._cuentas.pop(self._clave(cuenta), None)

    def reiniciar(self) -> None:
        self._cuentas.clear()

    def _limpiar(self, ahora: float) -> None:
        vencidas = [
            clave
            for clave, r in self._cuentas.items()
            if r.bloqueado_hasta <= ahora and ahora - r.inicio >= self.bloqueo_segundos
        ]
        for clave in vencidas:
            del self._cuentas[clave]
