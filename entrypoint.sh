#!/bin/sh
set -eu

if [ "${1:-}" = "uvicorn" ]; then
    echo "Waiting for PostgreSQL..."
    python - <<'PY'
import asyncio

import asyncpg

from docwatcher.config import Settings
from docwatcher.database import database_url


async def wait_for_postgres():
    params = database_url(Settings().db).translate_connect_args(username="user")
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
