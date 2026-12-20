from argparse import ArgumentParser

import uvicorn

from docwatcher.api import create_app
from docwatcher.config import Settings


def main() -> None:
    parser = ArgumentParser(
        description="Run the DocWatcher API on API_PORT (default 8000)."
    )
    parser.add_argument("--host", default="127.0.0.1", help="Address to listen on")
    args = parser.parse_args()
    settings = Settings()
    uvicorn.run(
        create_app(settings),
        host=args.host,
        port=settings.api_port,
        log_level=settings.log_level.lower(),
        access_log=False,
    )
