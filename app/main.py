import asyncio
import contextlib
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.deps import cerrar_usos_vencidos, notificador
from app.api.errors import register_exception_handlers
from app.api.v1.router import api_router
from app.core.config import settings
from app.infrastructure.db.session import engine

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)


logger = logging.getLogger(__name__)


async def _cerrar_usos_periodicamente(intervalo: int) -> None:
    """HU-AL-04: cierra los usos olvidados. Un fallo se registra y se reintenta después."""
    while True:
        await asyncio.sleep(intervalo)
        try:
            cerrados = await cerrar_usos_vencidos()
            if cerrados:
                logger.info("Usos cerrados automáticamente: %s", cerrados)
        except Exception:
            logger.exception("No se pudieron cerrar los usos vencidos")


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    notificador.initialize()
    intervalo = settings.uso_cierre_intervalo
    revision = asyncio.create_task(_cerrar_usos_periodicamente(intervalo)) if intervalo else None
    try:
        yield
    finally:
        if revision is not None:
            revision.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await revision
        await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="scei_qr API",
        description=(
            "API del sistema de control de equipos por QR (scei_qr). "
            "Contrato consumido por la app Flutter."
        ),
        version="1.0",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )

    origins = settings.cors_origins or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if "*" in origins else origins,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["*"],
    )

    register_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")
    return app


app = create_app()
