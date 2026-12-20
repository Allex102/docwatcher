.PHONY: build up stop down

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
	docker compose exec backend uv run alembic upgrade head
makemigration:
	docker compose exec backend uv run alembic revision --autogenerate
test:
	docker compose exec backend uv run pytest
lint:
	docker compose exec backend uv run ruff check .
format:
	docker compose exec backend uv run ruff format .
shell:
	docker compose exec backend bash
db:
	docker compose exec postgres psql -U postgres