#!/bin/sh
set -eu

# Only the container's service process binds a metrics socket. Tests started
# via compose exec can run application lifespans without colliding with it.
export METRICS_PORT="${DOCWATCHER_METRICS_PORT:-${METRICS_PORT:-0}}"

if [ "${1:-}" = "uvicorn" ]; then
    echo "Waiting for PostgreSQL..."
    python - <<'PY'
import asyncio

import asyncpg

from docwatcher.config import Settings
from docwatcher.database import database_url


async def wait_for_postgres():
    settings = Settings()
    if settings.app_env == "production" and not settings.jwt_secret_key:
        raise SystemExit("Set JWT_SECRET_KEY before starting the production API")
    params = database_url(settings.db).translate_connect_args(username="user")
    async with asyncio.timeout(30):
        while True:
            try:
                connection = await asyncpg.connect(**params)
            except (OSError, asyncpg.CannotConnectNowError):
                await asyncio.sleep(2)
            else:
                await connection.close()
                return


asyncio.run(wait_for_postgres())
PY

    echo "Running Alembic migrations..."
    alembic upgrade head
fi

exec "$@"
