"""Очистка незавершённых загрузок в S3."""

import asyncio
from argparse import ArgumentParser
from datetime import timedelta

from anyio import to_thread
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from docwatcher.documents.storage import DocumentStorage
from docwatcher.exceptions import BucketNotFound
from docwatcher.models.documents import PendingUpload


async def discard_upload(
    factory: async_sessionmaker[AsyncSession], storage: DocumentStorage, key: str
) -> None:
    """Удалить объект, только если загрузка не завершилась сохранением версии."""
    match = (PendingUpload.bucket == storage.bucket, PendingUpload.object_key == key)
    # UPDATE конкурирует с DELETE в транзакции сохранения версии. После успешного
    # COMMIT строки уже нет, поэтому даже при потере ответа объект останется в S3.
    async with factory.begin() as session:
        claimed = await session.scalar(
            update(PendingUpload)
            .where(*match)
            .values(cleaning=True)
            .returning(PendingUpload.object_key)
        )
    if claimed is None:
        return
    try:
        await to_thread.run_sync(storage.remove, key)
    except BucketNotFound:
        # Загрузка могла прерваться ещё до создания бакета.
        pass
    async with factory.begin() as session:
        await session.execute(delete(PendingUpload).where(*match))


async def recover_uploads(
    factory: async_sessionmaker[AsyncSession], storage: DocumentStorage, *, apply: bool
) -> int:
    """Подсчитать загрузки старше часа и при apply=True очистить их."""
    async with factory() as session:
        keys = list(
            await session.scalars(
                select(PendingUpload.object_key).where(
                    PendingUpload.bucket == storage.bucket,
                    PendingUpload.created_at < func.now() - timedelta(hours=1),
                )
            )
        )
    if apply:
        for key in keys:
            await discard_upload(factory, storage, key)
    return len(keys)


async def main() -> None:
    from docwatcher.main import create_app

    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply", action="store_true", help="Delete stale objects after stopping uploads"
    )
    args = parser.parse_args()
    app = create_app()
    async with app.router.lifespan_context(app):
        if not app.state.storage:
            parser.error("Configure S3 first")
        count = await recover_uploads(
            app.state.session_factory, app.state.storage, apply=args.apply
        )
        print(f"Stale uploads: {count} ({'processed' if args.apply else 'dry run'})")


if __name__ == "__main__":
    asyncio.run(main())
