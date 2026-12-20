FROM python:3.12-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.13.9 /uv /usr/local/bin/uv

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy

COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca_certs,target=/etc/ssl/certs/ca-certificates.crt \
    uv sync --system-certs --locked --no-install-project

COPY README.md ./
COPY src/ src/
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=secret,id=ca_certs,target=/etc/ssl/certs/ca-certificates.crt \
    uv sync --system-certs --locked --no-editable

COPY alembic.ini ./
COPY alembic/ alembic/
COPY tests/ tests/
RUN chmod -R a+rX pyproject.toml alembic.ini alembic src tests
USER 10001:10001
EXPOSE 8000
CMD ["uvicorn", "docwatcher.api:app", "--host", "0.0.0.0", "--port", "8000"]
