from asyncpg import PostgresError  # type: ignore[import-untyped]
from sqlalchemy import URL
from sqlalchemy.exc import SQLAlchemyError

from docwatcher.config import DatabaseSettings

DATABASE_ERRORS = (OSError, SQLAlchemyError, PostgresError)


def database_url(db: DatabaseSettings) -> URL:
    return URL.create(
        "postgresql+asyncpg",
        username=db.user,
        password=db.password.get_secret_value(),
        host=db.host,
        port=db.port,
        database=db.name,
    )
