"""Очистка незавершённых загрузок в S3."""

import asyncio
from argparse import ArgumentParser

from docwatcher.infrastructure.unit_of_work import UnitOfWork

from .cleanup import DocumentCleanup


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
        cleanup = DocumentCleanup(UnitOfWork(app.state.session_factory))
        count = await cleanup.recover_uploads(app.state.storage, apply=args.apply)
        print(f"Stale uploads: {count} ({'processed' if args.apply else 'dry run'})")


if __name__ == "__main__":
    asyncio.run(main())
