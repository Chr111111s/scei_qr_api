"""HU-GEN-01: la API no arranca sin una clave JWT propia.

Con una clave conocida (la que estaba en el código o en los ejemplos del repositorio) cualquiera
podría firmar un token de administrador.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import CLAVES_PUBLICAS, JWT_SECRET_MINIMO, Settings

RAIZ = Path(__file__).resolve().parents[1]
GENERAR = 'python -c "import secrets; print(secrets.token_hex(32))"'


def _ajustes(monkeypatch, **valores) -> Settings:
    # Sin .env ni variable de entorno: solo cuenta lo que pasa la prueba.
    monkeypatch.delenv("JWT_SECRET", raising=False)
    return Settings(_env_file=None, **valores)


def _error(monkeypatch, **valores) -> str:
    with pytest.raises(ValidationError) as exc:
        _ajustes(monkeypatch, **valores)
    return str(exc.value)


def test_sin_clave_no_arranca(monkeypatch) -> None:
    mensaje = _error(monkeypatch)
    assert "JWT_SECRET es obligatorio" in mensaje
    assert GENERAR in mensaje


@pytest.mark.parametrize("vacia", ["", "   "])
def test_clave_vacia(monkeypatch, vacia) -> None:
    assert "JWT_SECRET es obligatorio" in _error(monkeypatch, jwt_secret=vacia)


@pytest.mark.parametrize("publica", sorted(CLAVES_PUBLICAS))
def test_las_claves_del_repositorio_no_sirven(monkeypatch, publica) -> None:
    mensaje = _error(monkeypatch, jwt_secret=f"  {publica} ")
    assert "valor de ejemplo publicado en el repositorio" in mensaje
    assert GENERAR in mensaje


def test_las_claves_publicas_son_las_que_estuvieron_en_el_repo() -> None:
    assert CLAVES_PUBLICAS == {
        "dev-secret-cambiar-en-produccion-32-bytes-minimo",
        "cambia-este-secreto-en-produccion-32-bytes-minimo",
        "cambia-este-secreto-por-uno-de-32-bytes-o-mas",
    }
    # Ninguna sigue escrita en el código ni en los ejemplos.
    for archivo in ("app/core/config.py", "docker-compose.yml", ".env.example"):
        texto = (RAIZ / archivo).read_text(encoding="utf-8")
        if archivo == "app/core/config.py":
            texto = texto.split("CLAVES_PUBLICAS = frozenset(")[0]
        assert not any(clave in texto for clave in CLAVES_PUBLICAS), archivo


def test_largo_minimo(monkeypatch) -> None:
    assert JWT_SECRET_MINIMO == 32
    corta = "k" * (JWT_SECRET_MINIMO - 1)
    assert "al menos 32 caracteres" in _error(monkeypatch, jwt_secret=corta)
    # Los espacios alrededor no cuentan.
    assert "al menos 32" in _error(monkeypatch, jwt_secret=f"  {corta}  ")
    assert _ajustes(monkeypatch, jwt_secret=f" {'k' * 32} ").jwt_secret == "k" * 32


def test_la_variable_de_entorno_se_usa(monkeypatch) -> None:
    clave = "e" * 64
    monkeypatch.setenv("JWT_SECRET", clave)
    assert Settings(_env_file=None).jwt_secret == clave


def test_el_servidor_no_importa_sin_clave(tmp_path) -> None:
    """Falla al arrancar (y al migrar), no en el primer login."""
    entorno = {k: v for k, v in os.environ.items() if k != "JWT_SECRET"}
    r = subprocess.run(
        [sys.executable, "-c", "import app.main"],
        cwd=tmp_path,  # sin el .env del proyecto
        env={**entorno, "PYTHONPATH": str(RAIZ)},
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r.returncode != 0
    assert "JWT_SECRET es obligatorio" in r.stderr


def test_docker_compose_exige_la_clave() -> None:
    texto = (RAIZ / "docker-compose.yml").read_text(encoding="utf-8")
    assert "JWT_SECRET: ${JWT_SECRET:?Define JWT_SECRET en .env (ver .env.example)}" in texto


def test_env_example_no_trae_clave() -> None:
    texto = (RAIZ / ".env.example").read_text(encoding="utf-8")
    assert 'JWT_SECRET=""' in texto


async def test_con_la_clave_de_la_corrida_se_inicia_sesion(client) -> None:
    r = await client.post(
        "/api/v1/auth/login", json={"username": "admin", "password": "Password123!"}
    )
    assert r.status_code == 200, r.text
    equipos = await client.get(
        "/api/v1/equipos", headers={"Authorization": f"Bearer {r.json()['accessToken']}"}
    )
    assert equipos.status_code == 200


def test_el_error_no_muestra_la_clave(monkeypatch) -> None:
    corta = "mi-clave-real-pero-corta"
    assert corta not in _error(monkeypatch, jwt_secret=corta)
