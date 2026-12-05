import os
import secrets

# HU-GEN-01: la API no arranca sin JWT_SECRET; cada corrida usa una clave propia y aleatoria
# (las variables de entorno ganan al .env local).
os.environ["JWT_SECRET"] = secrets.token_hex(32)

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app


@pytest.fixture
async def client():
    transport = ASGITransport(app=app)
    async with app.router.lifespan_context(app):
        async with AsyncClient(transport=transport, base_url="http://testserver") as http:
            yield http


@pytest.fixture(autouse=True)
def _limite_login_limpio():
    # Cada prueba empieza sin intentos fallidos de las anteriores.
    from app.api.deps import limite_login

    limite_login.reiniciar()
    yield
    limite_login.reiniciar()
