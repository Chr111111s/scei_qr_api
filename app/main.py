import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from app.api.errors import register_exception_handlers
from app.api.middleware import RequestLoggingMiddleware
from app.api.v1.router import api_router
from app.core.config import settings
from app.infrastructure.db.session import engine
from app.infrastructure.notifications.fcm import FcmNotifier

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    datefmt="%Y-%m-%dT%H:%M:%S%z",
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings.upload_path.mkdir(parents=True, exist_ok=True)
    notifier = FcmNotifier(settings)
    notifier.initialize()
    app.state.fcm_notifier = notifier
    yield
    await engine.dispose()


def create_app() -> FastAPI:
    app = FastAPI(
        title="scei_qr API",
        description=(
            "API del sistema de control de equipos por QR (scei_qr). "
            "Contrato consumido por la app Flutter."
        ),
        version="1.0",
        docs_url="/api/docs" if settings.docs_available else None,
        redoc_url=None,
        openapi_url="/api/openapi.json" if settings.docs_available else None,
        lifespan=lifespan,
    )

    origins = settings.cors_origins or ["*"]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"] if "*" in origins else origins,
        allow_methods=["GET", "POST", "PATCH", "PUT", "DELETE"],
        allow_headers=["*"],
    )

    app.add_middleware(RequestLoggingMiddleware)
    register_exception_handlers(app)
    app.include_router(api_router, prefix="/api/v1")

    settings.upload_path.mkdir(parents=True, exist_ok=True)
    app.mount(
        "/uploads",
        StaticFiles(directory=str(settings.upload_path)),
        name="uploads",
    )
    return app


app = create_app()
