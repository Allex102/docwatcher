import asyncio
from dataclasses import dataclass

from anyio import to_thread

from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import DatabaseUnavailable, StorageUnavailable

from .repository import HealthRepository


@dataclass(frozen=True)
class CheckReadiness:
    database: HealthRepository
    storage: DocumentStorage | None

    async def execute(self) -> None:
        try:
            async with asyncio.timeout(3):
                await self.database.ping()
        except TimeoutError as exc:
            raise DatabaseUnavailable from exc

        if self.storage is not None:
            try:
                async with asyncio.timeout(3):
                    exists = await to_thread.run_sync(
                        self.storage.bucket_exists, abandon_on_cancel=True
                    )
                    # The bucket is created on the first upload.
                    if not exists and await self.database.has_versions():
                        raise StorageUnavailable
            except OSError as exc:
                raise StorageUnavailable from exc
