.PHONY: build up stop down logs migrate makemigration test test-integration test-ingestion lint format shell db hooks-install hooks

export LOCAL_UID ?= $(shell id -u)
export LOCAL_GID ?= $(shell id -g)

build:
	docker compose up --build

up:
	docker compose up --no-build --wait

stop:
	docker compose stop

down:
	docker compose down

logs:
	docker compose logs -f

migrate:
	docker compose exec backend alembic upgrade head

makemigration:
	docker compose exec backend alembic revision --autogenerate

test:
	docker compose exec backend pytest -p no:cacheprovider

test-integration:
	docker compose exec -e APP_ENV=testing -e RUN_POSTGRES_TESTS=1 -e RUN_STORAGE_TESTS=1 backend pytest -p no:cacheprovider -m postgres

test-ingestion:
	docker compose exec -e API_PORT=8000 -e APP_ENV=testing -e RUN_KAFKA_TESTS=1 backend pytest -p no:cacheprovider tests/integration/test_kafka.py

lint:
	docker compose exec backend ruff check src tests alembic/env.py

format:
	docker compose exec backend ruff format src tests alembic/env.py

shell:
	docker compose exec backend bash

db:
	docker compose exec postgres sh -c 'exec psql -U "$$POSTGRES_USER" -d "$$POSTGRES_DB"'

hooks-install:
	uv run --locked pre-commit install

hooks:
	uv run --locked pre-commit run --all-files
	uv run --locked pre-commit run --all-files --hook-stage pre-push

fix:
	uv run --locked ruff check . --fix
	uv run --locked black --line-length 100 .
	uv run --locked mypy .