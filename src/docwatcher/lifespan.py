from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    async_sessionmaker,
    create_async_engine,
)
from starlette.types import StatelessLifespan

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.documents.storage import DocumentStorage
from docwatcher.middleware.request_logging import configure_logging


def create_lifespan(settings: Settings | None = None) -> StatelessLifespan[FastAPI]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or Settings()

        async with AsyncExitStack() as stack:
            stack.enter_context(configure_logging(config.log_level))
            engine = create_async_engine(
                database_url(config.db),
                pool_pre_ping=True,
                hide_parameters=True,
            )
            stack.push_async_callback(engine.dispose)
            factory = async_sessionmaker(engine, expire_on_commit=False)

            storage = DocumentStorage(config.minio) if config.minio else None
            if storage:
                stack.callback(storage.close)
            app.state.storage = storage
            app.state.settings = config
            app.state.engine = engine
            app.state.session_factory = factory
            try:
                yield
            finally:
                del (
                    app.state.storage,
                    app.state.session_factory,
                    app.state.engine,
                    app.state.settings,
                )

    return lifespan
