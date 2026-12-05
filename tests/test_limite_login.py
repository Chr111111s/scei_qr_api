"""HU-AL-01, HU-ST-01, HU-AD-01: demasiados fallos de inicio de sesión bloquean la cuenta.

5 fallos seguidos (en 15 minutos) la bloquean 15 minutos: responde 429 con Retry-After, aunque
la contraseña sea correcta. Se cuenta por cuenta escrita, no por IP, y también las cuentas que
no existen.
"""

import pytest
from pydantic import ValidationError

from app.api.deps import limite_login
from app.application.services.limite_login import LimiteIntentosLogin, mensaje_bloqueo
from app.core.config import Settings
from app.domain.exceptions import TooManyRequestsError

LOGIN = "/api/v1/auth/login"
CLAVE = "Password123!"
MALA = "NoEsLaClave1"
BLOQUEO = 15 * 60


class _Reloj:
    def __init__(self) -> None:
        self.ahora = 1000.0

    def __call__(self) -> float:
        return self.ahora


@pytest.fixture
def reloj(monkeypatch) -> _Reloj:
    r = _Reloj()
    monkeypatch.setattr(limite_login, "_reloj", r)
    return r


async def _entrar(client, usuario: str, clave: str):
    return await client.post(LOGIN, json={"username": usuario, "password": clave})


async def _fallar(client, usuario: str, veces: int) -> list[int]:
    return [(await _entrar(client, usuario, MALA)).status_code for _ in range(veces)]


# --- Por la API -------------------------------------------------------------------------------


def test_valores_por_defecto() -> None:
    assert limite_login.max_intentos == 5
    assert limite_login.bloqueo_segundos == BLOQUEO


async def test_al_quinto_fallo_se_bloquea(client, reloj) -> None:
    assert await _fallar(client, "admin", 4) == [401] * 4

    r = await _entrar(client, "admin", MALA)
    assert r.status_code == 429
    assert r.headers["retry-after"] == str(BLOQUEO)
    cuerpo = r.json()
    assert cuerpo["statusCode"] == 429
    assert cuerpo["error"] == "Too Many Requests"
    assert cuerpo["message"] == (
        "Demasiados intentos fallidos. Espera 15 minutos e inténtalo de nuevo."
    )


async def test_bloqueada_ni_con_la_contrasena_correcta(client, reloj) -> None:
    await _fallar(client, "admin", 5)
    reloj.ahora += 60

    r = await _entrar(client, "admin", CLAVE)
    assert r.status_code == 429
    assert r.headers["retry-after"] == str(BLOQUEO - 60)
    assert "Espera 14 minutos" in r.json()["message"]
    assert "accessToken" not in r.json()


async def test_el_bloqueo_se_quita_solo(client, reloj) -> None:
    await _fallar(client, "admin", 5)
    reloj.ahora += BLOQUEO - 1
    r = await _entrar(client, "admin", CLAVE)
    assert r.status_code == 429
    assert r.headers["retry-after"] == "1"
    assert "Espera 1 minuto e" in r.json()["message"]

    reloj.ahora += 1
    assert (await _entrar(client, "admin", CLAVE)).status_code == 200


async def test_despues_del_bloqueo_vuelve_a_tener_5_intentos(client, reloj) -> None:
    await _fallar(client, "admin", 5)
    reloj.ahora += BLOQUEO
    assert await _fallar(client, "admin", 5) == [401] * 4 + [429]


async def test_un_inicio_correcto_reinicia_el_conteo(client, reloj) -> None:
    await _fallar(client, "admin", 4)
    assert (await _entrar(client, "admin", CLAVE)).status_code == 200
    assert await _fallar(client, "admin", 5) == [401] * 4 + [429]


async def test_los_fallos_viejos_ya_no_cuentan(client, reloj) -> None:
    await _fallar(client, "admin", 4)
    reloj.ahora += BLOQUEO
    assert await _fallar(client, "admin", 4) == [401] * 4
    assert (await _entrar(client, "admin", CLAVE)).status_code == 200


async def test_mayusculas_y_espacios_son_la_misma_cuenta(client, reloj) -> None:
    for usuario in ["Admin", " admin", "ADMIN ", "admin", "aDmIn"]:
        await _entrar(client, usuario, MALA)
    assert (await _entrar(client, "admin", CLAVE)).status_code == 429


async def test_otra_cuenta_no_se_bloquea(client, reloj) -> None:
    await _fallar(client, "admin", 5)
    assert (await _entrar(client, "soporte", CLAVE)).status_code == 200


async def test_una_cuenta_que_no_existe_se_bloquea_igual(client, reloj) -> None:
    """Si no, el 429 diría qué cuentas existen."""
    assert await _fallar(client, "no-existe-nadie", 5) == [401] * 4 + [429]
    assert await _fallar(client, "no-existe-nadie", 1) == [429]


async def test_el_limite_se_toma_de_la_configuracion(client, reloj) -> None:
    original = limite_login.max_intentos
    limite_login.max_intentos = 1
    try:
        r = await _entrar(client, "admin", MALA)
    finally:
        limite_login.max_intentos = original
    assert r.status_code == 429


async def test_una_peticion_invalida_no_cuenta(client, reloj) -> None:
    for _ in range(6):
        r = await client.post(LOGIN, json={"username": "admin", "password": "123"})
        assert r.status_code == 400
    assert (await _entrar(client, "admin", CLAVE)).status_code == 200


# --- La clase sola ----------------------------------------------------------------------------


def _limite(max_intentos: int = 3, bloqueo: int = 600) -> tuple[LimiteIntentosLogin, _Reloj]:
    r = _Reloj()
    return LimiteIntentosLogin(max_intentos, bloqueo, reloj=r), r


def _falla(limite: LimiteIntentosLogin, cuenta: str = "ana") -> None:
    limite.intentar(cuenta)
    limite.fallo(cuenta)


def test_reiniciar_borra_todo() -> None:
    limite, _ = _limite(max_intentos=2)
    _falla(limite)
    with pytest.raises(TooManyRequestsError):
        _falla(limite)
    limite.reiniciar()
    _falla(limite)


def test_intentos_al_mismo_tiempo_se_cuentan_antes() -> None:
    """Varios intentos que llegan juntos (antes de saber si fallaron) no pasan del límite."""
    limite, _ = _limite(max_intentos=3)
    for _ in range(3):
        limite.intentar("ana")
    with pytest.raises(TooManyRequestsError):
        limite.fallo("ana")
    with pytest.raises(TooManyRequestsError):
        limite.intentar("ana")


def test_retry_after_redondea_hacia_arriba() -> None:
    limite, reloj = _limite(max_intentos=1, bloqueo=600)
    with pytest.raises(TooManyRequestsError):
        _falla(limite)
    reloj.ahora += 0.4
    with pytest.raises(TooManyRequestsError) as exc:
        limite.intentar("ana")
    assert exc.value.retry_after == 600
    reloj.ahora += 599.5
    with pytest.raises(TooManyRequestsError) as exc:
        limite.intentar("ana")
    assert exc.value.retry_after == 1


@pytest.mark.parametrize(
    ("segundos", "texto"),
    [
        (1, "1 minuto e"),
        (59, "1 minuto e"),
        (60, "1 minuto e"),
        (61, "2 minutos"),
        (900, "15 minutos"),
    ],
)
def test_mensaje_en_minutos(segundos: int, texto: str) -> None:
    assert f"Espera {texto}" in mensaje_bloqueo(segundos)


def test_se_limpian_las_cuentas_que_ya_no_cuentan(monkeypatch) -> None:
    import app.application.services.limite_login as modulo

    monkeypatch.setattr(modulo, "_LIMPIAR_DESDE", 3)
    limite, reloj = _limite(max_intentos=1, bloqueo=600)
    limite.intentar("vieja")
    with pytest.raises(TooManyRequestsError):
        _falla(limite, "bloqueada")
    reloj.ahora += 300
    limite.intentar("reciente")
    reloj.ahora += 300  # "vieja" y "bloqueada" ya vencieron; "reciente" no.
    limite.intentar("nueva")
    assert set(limite._cuentas) == {"reciente", "nueva"}
    # Sin llegar al tope no se limpia.
    limite.intentar("otra")
    assert "otra" in limite._cuentas


# --- Configuración ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    "valores",
    [
        {"login_max_intentos": 0},
        {"login_max_intentos": 101},
        {"login_bloqueo_minutos": 0},
        {"login_bloqueo_minutos": 1441},
    ],
)
def test_configuracion_invalida(valores) -> None:
    with pytest.raises(ValidationError, match="LOGIN_"):
        Settings(_env_file=None, **valores)


def test_configuracion_en_los_limites() -> None:
    ajustes = Settings(_env_file=None, login_max_intentos=100, login_bloqueo_minutos=1440)
    assert (ajustes.login_max_intentos, ajustes.login_bloqueo_minutos) == (100, 1440)
    ajustes = Settings(_env_file=None, login_max_intentos=1, login_bloqueo_minutos=1)
    assert (ajustes.login_max_intentos, ajustes.login_bloqueo_minutos) == (1, 1)


def test_no_se_limpia_una_cuenta_que_sigue_bloqueada(monkeypatch) -> None:
    """Su ventana empezó hace más de 15 minutos, pero se bloqueó después: sigue bloqueada."""
    import app.application.services.limite_login as modulo

    monkeypatch.setattr(modulo, "_LIMPIAR_DESDE", 2)
    limite, reloj = _limite(max_intentos=2, bloqueo=600)
    _falla(limite)
    reloj.ahora += 300
    with pytest.raises(TooManyRequestsError):
        _falla(limite)
    limite.intentar("otra")
    reloj.ahora += 300  # la ventana de "ana" ya venció, su bloqueo no (faltan 300 s)
    limite.intentar("nueva")
    assert "ana" in limite._cuentas
    with pytest.raises(TooManyRequestsError) as exc:
        limite.intentar("ana")
    assert exc.value.retry_after == 300
