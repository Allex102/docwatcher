.PHONY: monitoring test-monitoring all build-all test-all build up stop down logs migrate makemigration test test-auth test-integration test-ingestion vectors rag test-vectors test-rag test-rag-quality advanced test-advanced test-agent test-reranker test-retrieval-quality lint format shell db hooks-install hooks

.PHONY: frontend test-frontend test-frontend-e2e frontend-types test-evaluation release release-all check-release

RELEASE_COMPOSE = docker compose -f docker-compose.yml -f docker-compose.release.yml
EVALUATION_PROFILE ?= semantic
EVALUATION_GRADING ?= lexical

export LOCAL_UID ?= $(shell id -u)
export LOCAL_GID ?= $(shell id -g)

build:
	docker compose up --build

up:
	docker compose up --no-build --wait

stop:
	docker compose --profile vectors --profile rag --profile advanced --profile monitoring stop

down:
	docker compose --profile vectors --profile rag --profile advanced --profile monitoring down

logs:
	docker compose --profile vectors --profile rag --profile advanced --profile monitoring logs -f

migrate:
	docker compose exec backend alembic upgrade head

makemigration:
	docker compose exec backend alembic revision --autogenerate

test:
	docker compose exec backend pytest -p no:cacheprovider

monitoring:
	docker compose --profile monitoring up --wait prometheus grafana

test-monitoring:
	docker compose exec -T -e APP_ENV=testing -e LANGFUSE_ENABLED=false -e RUN_MONITORING_TESTS=1 \
		backend pytest -p no:cacheprovider tests/unit/core/test_observability.py tests/integration/test_monitoring.py
	docker compose exec -T prometheus promtool check config /etc/prometheus/prometheus.yml

test-auth:
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_POSTGRES_TESTS=1 backend pytest -p no:cacheprovider \
		tests/unit/api/test_auth.py tests/integration/test_auth.py tests/integration/test_advanced_rag.py

test-integration:
	docker compose exec -e APP_ENV=testing -e RUN_POSTGRES_TESTS=1 -e RUN_STORAGE_TESTS=1 backend pytest -p no:cacheprovider -m postgres

test-ingestion:
	docker compose exec -e API_PORT=8000 -e APP_ENV=testing -e RUN_KAFKA_TESTS=1 backend pytest -p no:cacheprovider tests/e2e/test_kafka.py

vectors:
	docker compose --profile vectors up --build --wait

rag:
	docker compose --profile vectors --profile rag up --build --wait

advanced: build-all

build-all:
	docker compose --profile vectors --profile rag --profile advanced up --build --wait

frontend:
	docker compose up --build --wait frontend

test-frontend:
	docker compose build frontend
	docker compose run --rm --no-deps -T frontend nginx -t

test-frontend-e2e:
	npm --prefix frontend run e2e

frontend-types:
	uv run --locked python -c 'from docwatcher.main import app; import json; print(json.dumps(app.openapi()))' > frontend/openapi.json
	npm --prefix frontend run generate

test-all: test-frontend
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T backend alembic check
	docker compose exec -T -e API_PORT=8000 -e APP_ENV=testing \
		-e RUN_POSTGRES_TESTS=1 -e RUN_STORAGE_TESTS=1 -e RUN_KAFKA_TESTS=1 \
		-e RUN_VECTOR_TESTS=1 -e RUN_LLM_TESTS=1 -e RUN_RERANK_TESTS=1 -e RUN_AGENT_TESTS=1 \
		backend pytest -p no:cacheprovider -ra

all: build-all
	$(MAKE) test-all

test-vectors:
	docker compose exec backend alembic current --check-heads
	docker compose exec -e API_PORT=8000 -e APP_ENV=testing -e RUN_VECTOR_TESTS=1 -e RUN_STORAGE_TESTS=1 backend pytest -p no:cacheprovider tests/integration tests/e2e/test_vectors.py -k test_vector

test-rag:
	docker compose exec backend alembic current --check-heads
	docker compose exec -e API_PORT=8000 -e APP_ENV=testing -e RUN_VECTOR_TESTS=1 -e RUN_LLM_TESTS=1 backend pytest -p no:cacheprovider tests/e2e/test_vectors.py

.PHONY: test-severny
test-severny:
	@test -f "$(ARCHIVE)" || { echo "make test-severny ARCHIVE=/path/to/severny_vector_100_docx.zip"; exit 1; }
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_VECTOR_TESTS=1 -e RUN_LLM_TESTS=1 \
		-e SEVERNY_VECTOR_ZIP=- -e SEVERNY_QUICK="$(QUICK)" backend pytest -p no:cacheprovider -qs tests/e2e/test_severny_vector.py < "$(ARCHIVE)"

test-rag-quality:
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_LLM_TESTS=1 \
		$(if $(QUALITY_MIN_SCORE),-e RAG_MIN_SCORE="$(QUALITY_MIN_SCORE)") \
		backend pytest -p no:cacheprovider -q tests/e2e/test_rag_quality.py::test_rag_quality \
			'tests/e2e/test_rag_quality.py::test_jwt_rag_access[llm]'

test-evaluation:
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_POSTGRES_TESTS=1 -e RUN_LLM_TESTS=1 \
		-e EVALUATION_PROFILE="$(EVALUATION_PROFILE)" -e EVALUATION_GRADING="$(EVALUATION_GRADING)" \
		backend pytest -p no:cacheprovider -q tests/unit/rag/test_evaluation.py \
		tests/integration/test_evaluation.py tests/e2e/test_rag_quality.py::test_evaluation_dataset

release:
	$(RELEASE_COMPOSE) up --build --wait
	$(MAKE) check-release

release-all:
	@$(RELEASE_COMPOSE) config --environment | grep -Eq '^EMBEDDING_REVISION=[0-9a-fA-F]{40}$$' || \
		{ echo "Set EMBEDDING_REVISION to the full 40-character commit for production"; exit 1; }
	$(RELEASE_COMPOSE) --profile vectors --profile rag --profile advanced up --build --wait
	$(MAKE) check-release

check-release:
	$(RELEASE_COMPOSE) exec -T frontend nginx -t
	$(RELEASE_COMPOSE) exec -T frontend wget -Y off -qO /dev/null http://127.0.0.1:8080/documents
	$(RELEASE_COMPOSE) exec -T backend alembic current --check-heads
	$(RELEASE_COMPOSE) exec -T backend alembic check
	$(RELEASE_COMPOSE) exec -T backend python - < scripts/check_release.py

test-reranker:
	docker compose --profile advanced up --wait reranker
	docker compose --profile advanced run --rm --build --no-deps -T --entrypoint pytest \
		-e APP_ENV=testing -e RUN_RERANK_TESTS=1 backend \
		-p no:cacheprovider -q tests/integration/test_reranker.py

test-retrieval-quality:
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_VECTOR_TESTS=1 -e RUN_RERANK_TESTS=1 \
		$(if $(QUALITY_MIN_SCORE),-e RAG_MIN_SCORE="$(QUALITY_MIN_SCORE)") \
		backend pytest -p no:cacheprovider -q tests/e2e/test_rag_quality.py::test_advanced_retrieval_quality

test-agent:
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_POSTGRES_TESTS=1 \
		-e RUN_LLM_TESTS=1 -e RUN_RERANK_TESTS=1 -e RUN_AGENT_TESTS=1 \
		$(if $(QUALITY_MIN_SCORE),-e RAG_MIN_SCORE="$(QUALITY_MIN_SCORE)") \
		backend pytest -p no:cacheprovider -q tests/unit/rag/test_agent.py tests/unit/rag/test_advanced_rag.py tests/integration/test_advanced_rag.py \
			tests/e2e/test_rag_quality.py::test_agent_multihop \
			tests/e2e/test_rag_quality.py::test_agent_version_comparison \
			'tests/e2e/test_rag_quality.py::test_rag_quality[advanced]' \
			'tests/e2e/test_rag_quality.py::test_rag_quality[agentic]'

test-advanced:
	docker compose exec -T backend alembic current --check-heads
	docker compose exec -T -e APP_ENV=testing -e RUN_POSTGRES_TESTS=1 \
		-e RUN_VECTOR_TESTS=1 -e RUN_LLM_TESTS=1 -e RUN_RERANK_TESTS=1 \
		$(if $(QUALITY_MIN_SCORE),-e RAG_MIN_SCORE="$(QUALITY_MIN_SCORE)") \
		backend pytest -p no:cacheprovider -q tests/unit/rag/test_advanced_rag.py tests/unit/rag/test_context_boundaries.py \
			tests/unit/rag/test_retrieval_quality.py tests/integration tests/e2e/test_rag_quality.py -k "advanced or context_boundaries or retrieval_quality"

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
