from fastapi import FastAPI

from docwatcher import __version__
from docwatcher.api.documents import router as documents_router
from docwatcher.api.health import router as health_router
from docwatcher.api.rag import router as rag_router
from docwatcher.config import Settings
from docwatcher.exceptions.handler import register_error_handlers
from docwatcher.lifespan import create_lifespan
from docwatcher.middleware.request_logging import log_request


def create_app(settings: Settings | None = None) -> FastAPI:
    app = FastAPI(
        title="DocWatcher",
        version=__version__,
        lifespan=create_lifespan(settings),
    )

    app.middleware("http")(log_request)
    register_error_handlers(app)

    app.include_router(health_router)
    app.include_router(documents_router)

    app.include_router(rag_router)

    return app


app = create_app()
