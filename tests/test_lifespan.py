import asyncio
from contextlib import nullcontext
from unittest.mock import AsyncMock, MagicMock

import pytest

from docwatcher import lifespan
from docwatcher.config import Settings
from docwatcher.main import create_app
from docwatcher.middleware.request_logging import logger


@pytest.mark.parametrize("failure", ["none", "startup", "request", "cancel"])
async def test_lifespan_releases_resources(failure: str, monkeypatch: pytest.MonkeyPatch) -> None:
    engine = MagicMock()
    engine.dispose = AsyncMock()
    monkeypatch.setattr(lifespan, "create_async_engine", MagicMock(return_value=engine))
    if failure == "startup":
        monkeypatch.setattr(lifespan, "async_sessionmaker", MagicMock(side_effect=RuntimeError))
    app = create_app(Settings(_env_file="env.example"))
    original_logging = (logger.level, logger.propagate, list(logger.handlers))
    expected = asyncio.CancelledError if failure == "cancel" else RuntimeError

    with pytest.raises(expected) if failure != "none" else nullcontext():
        async with app.router.lifespan_context(app):
            assert app.state.engine is engine
            assert app.state.session_factory is not None
            engine.dispose.assert_not_awaited()
            if failure == "request":
                raise RuntimeError
            if failure == "cancel":
                raise asyncio.CancelledError

    engine.dispose.assert_awaited_once_with()
    for name in ("engine", "session_factory", "settings"):
        assert not hasattr(app.state, name)
    assert (logger.level, logger.propagate, logger.handlers) == original_logging
