from sqlalchemy import URL

from docwatcher.config import DatabaseSettings


def database_url(db: DatabaseSettings) -> URL:
    return URL.create(
        "postgresql+asyncpg",
        username=db.user,
        password=db.password.get_secret_value(),
        host=db.host,
        port=db.port,
        database=db.name,
    )
