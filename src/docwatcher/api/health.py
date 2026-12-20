import asyncio

from asyncpg import PostgresError  # type: ignore[import-untyped]
from fastapi import APIRouter, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from docwatcher.exceptions.base import DatabaseUnavailable

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> dict[str, str]:
    try:
        async with asyncio.timeout(3):
            async with request.app.state.engine.connect() as connection:
                await connection.execute(text("SELECT 1"))

    except (OSError, SQLAlchemyError, PostgresError) as exc:
        raise DatabaseUnavailable from exc

    return {"status": "ready"}
