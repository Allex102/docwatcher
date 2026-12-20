from collections.abc import AsyncIterator
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy import URL
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.config import DatabaseSettings, Settings


def database_url(db: DatabaseSettings | None = None) -> URL:
    db = db or Settings().db
    return URL.create(
        "postgresql+asyncpg",
        username=db.user,
        password=db.password.get_secret_value(),
        host=db.host,
        port=db.port,
        database=db.name,
    )


async def get_session(request: Request) -> AsyncIterator[AsyncSession]:
    factory: async_sessionmaker[AsyncSession] = request.app.state.session_factory
    async with factory.begin() as session:
        yield session


# Finish the transaction before FastAPI sends a successful response.
SessionDep = Annotated[AsyncSession, Depends(get_session, scope="function")]
