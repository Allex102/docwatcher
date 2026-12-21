import asyncio

from anyio import to_thread
from asyncpg import PostgresError  # type: ignore[import-untyped]
from fastapi import APIRouter, Request
from sqlalchemy import select, text
from sqlalchemy.exc import SQLAlchemyError

from docwatcher.exceptions.base import DatabaseUnavailable, StorageUnavailable
from docwatcher.models import DocumentVersion

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("")
async def health() -> dict[str, str]:
    """Проверка работоспособности API без обращения к внешним сервисам."""
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    """Проверка подключения к PostgreSQL и настроенному хранилищу S3."""
    try:
        async with asyncio.timeout(3):
            async with request.app.state.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))

    except (OSError, SQLAlchemyError, PostgresError) as exc:
        raise DatabaseUnavailable from exc

    storage = getattr(request.app.state, "storage", None)
    if storage:
        try:
            async with asyncio.timeout(3):
                exists = await to_thread.run_sync(storage.bucket_exists, abandon_on_cancel=True)
                # До первой загрузки бакет может отсутствовать. Его создаёт запись в S3.
                if not exists:
                    async with request.app.state.engine.connect() as connection:
                        if await connection.scalar(select(DocumentVersion.id).limit(1)) is not None:
                            raise StorageUnavailable
        except TimeoutError as exc:
            raise StorageUnavailable from exc
        except (OSError, SQLAlchemyError, PostgresError) as exc:
            raise DatabaseUnavailable from exc

    return {"status": "ready"}
