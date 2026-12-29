from asyncpg import PostgresError  # type: ignore[import-untyped]
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncEngine

from docwatcher.exceptions import DatabaseUnavailable
from docwatcher.models import DocumentVersion


class HealthRepository:
    def __init__(self, engine: AsyncEngine):
        self.engine = engine

    async def ping(self) -> None:
        try:
            async with self.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))
        except (OSError, SQLAlchemyError, PostgresError) as exc:
            raise DatabaseUnavailable from exc

    async def has_versions(self) -> bool:
        try:
            async with self.engine.connect() as connection:
                return await connection.scalar(select(DocumentVersion.id).limit(1)) is not None
        except (OSError, SQLAlchemyError, PostgresError) as exc:
            raise DatabaseUnavailable from exc
