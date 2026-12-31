FROM ghcr.io/astral-sh/uv:0.13.9 AS uv
FROM python:3.12-slim-bookworm AS base

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    RUFF_CACHE_DIR=/tmp/ruff

RUN useradd --create-home --uid 1000 --shell /bin/bash docwatcher
COPY pyproject.toml uv.lock ./
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
EXPOSE 8000

FROM base AS runtime
RUN --mount=type=bind,from=uv,source=/uv,target=/usr/local/bin/uv \
    --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca_certs,target=/etc/ssl/certs/ca-certificates.crt \
    uv sync --system-certs --locked --no-dev --no-install-project

FROM base AS development
COPY --from=uv /uv /usr/local/bin/uv
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca_certs,target=/etc/ssl/certs/ca-certificates.crt \
    uv sync --system-certs --locked --no-install-project
RUN --mount=type=bind,target=/build \
    cp -R /build/src /build/alembic /build/alembic.ini /build/tests /app/ && \
    chmod -R a+rX pyproject.toml alembic.ini alembic src tests && \
    install -m 755 /build/entrypoint.sh /usr/local/bin/entrypoint.sh
USER 1000:1000
CMD ["uvicorn", "docwatcher.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--reload", "--reload-dir", "/app/src"]

FROM runtime AS release
ENV APP_ENV=production
RUN --mount=type=bind,target=/build \
    cp -R /build/src /build/alembic /build/alembic.ini /app/ && \
    chmod -R a+rX pyproject.toml alembic.ini alembic src && \
    install -m 755 /build/entrypoint.sh /usr/local/bin/entrypoint.sh
USER 1000:1000
CMD ["uvicorn", "docwatcher.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8000", "--no-access-log"]
