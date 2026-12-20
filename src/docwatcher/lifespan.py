from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    async_sessionmaker,
    create_async_engine,
)

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.middleware.request_logging import configure_logging


def create_lifespan(settings: Settings | None = None):
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or Settings()

        configure_logging(config.log_level)

        engine = create_async_engine(
            database_url(config.db),
            pool_pre_ping=True,
            hide_parameters=True,
        )

        app.state.settings = config
        app.state.engine = engine
        app.state.session_factory = async_sessionmaker(
            engine,
            expire_on_commit=False,
        )

        try:
            yield
        finally:
            await engine.dispose()

    return lifespan
