from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager

import httpx
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import (
    async_sessionmaker,
    create_async_engine,
)
from starlette.types import StatelessLifespan

from docwatcher.config import Settings
from docwatcher.database import database_url
from docwatcher.documents.storage import DocumentStorage
from docwatcher.indexing.embeddings import TEI
from docwatcher.indexing.qdrant import Qdrant
from docwatcher.llm.llama_cpp import LlamaCpp
from docwatcher.middleware.limits import RateLimits
from docwatcher.middleware.request_logging import configure_logging
from docwatcher.observability import metrics
from docwatcher.observability.tracing import langfuse
from docwatcher.rag.generation import Generator
from docwatcher.rag.reranking import TEIReranker
from docwatcher.rag.retrieval import Retriever


def create_lifespan(settings: Settings | None = None) -> StatelessLifespan[FastAPI]:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        config = settings or Settings()

        async with AsyncExitStack() as stack:
            stack.enter_context(configure_logging(config.log_level))
            stack.enter_context(metrics.serve(config))
            engine = create_async_engine(
                database_url(config.db),
                pool_pre_ping=True,
                hide_parameters=True,
            )
            stack.push_async_callback(engine.dispose)
            factory = async_sessionmaker(engine, expire_on_commit=False)

            storage = DocumentStorage(config.s3) if config.s3 else None
            if storage:
                stack.callback(storage.close)

            async def client(url: str, timeout: int) -> httpx.AsyncClient:
                return await stack.enter_async_context(
                    httpx.AsyncClient(base_url=url, timeout=timeout, trust_env=False)
                )

            provider = TEI(
                await client(str(config.embedding_url), config.embedding_timeout),
                config.embedding_model,
                config.embedding_revision,
            )
            store = Qdrant(
                await client(str(config.qdrant_url), config.qdrant_timeout),
                config.qdrant_collection,
            )
            app.state.tracer = await stack.enter_async_context(langfuse(config))
            app.state.retriever = Retriever(provider, store, config.cache_limit)
            app.state.reranker = TEIReranker(
                await client(str(config.reranker_url), config.reranker_timeout),
                config.reranker_timeout,
            )
            app.state.generator = Generator(
                LlamaCpp(await client(str(config.llm_url), config.llm_timeout), config), config
            )
            app.state.storage = storage
            app.state.settings = config
            app.state.limits = RateLimits(config)
            app.state.engine = engine
            app.state.session_factory = factory
            try:
                yield
            finally:
                del (
                    app.state.generator,
                    app.state.reranker,
                    app.state.retriever,
                    app.state.storage,
                    app.state.session_factory,
                    app.state.engine,
                    app.state.settings,
                    app.state.limits,
                    app.state.tracer,
                )

    return lifespan
