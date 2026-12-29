from fastapi import APIRouter

from docwatcher.dependencies.health import Readiness
from docwatcher.schemas.health import HealthStatus

router = APIRouter(
    prefix="/health",
    tags=["Health"],
)


@router.get("", response_model=dict[str, str])
async def health() -> HealthStatus:
    """Проверка работоспособности API без обращения к внешним сервисам."""
    return {"status": "ok"}


@router.get("/ready", response_model=dict[str, str])
async def ready(check: Readiness) -> HealthStatus:
    """Проверка подключения к PostgreSQL и настроенному хранилищу S3."""
    await check.execute()
    return {"status": "ready"}
