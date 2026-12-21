# Enterprise RAG Platform

## Локальный запуск через Docker Compose

Нужны Docker Engine с BuildKit и Docker Compose v2 с поддержкой `--wait`. Выполните команды из корня проекта. Если `.env` уже есть, команда копирования сохранит его. Добавьте отсутствующие `S3_*` из `env.example`. Проверьте `DB_USER`, `DB_PASSWORD` и `DB_NAME` для локальной базы.

Если вы уже загружали документы в MinIO, сначала выполните [перенос оригиналов](#перенос-существующих-оригиналов).

При переходе с прежних сервисов `db`, `api` и `migrate` один раз выполните `docker compose down --remove-orphans` перед запуском. Команда удалит старые контейнеры проекта и сохранит именованный том `postgres_data`. Чтобы подключить существующую базу, сохраните имя Compose-проекта и прежние учётные данные PostgreSQL.

```bash
cp -n env.example .env
docker compose up --build --wait
docker compose ps
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/health/ready
```

Compose запускает три сервиса. После проверки готовности `seaweedfs` и `postgres` (PostgreSQL 16) в контейнере `backend` выполняется `entrypoint.sh`. Скрипт проверяет подключение к БД, применяет `alembic upgrade head` и запускает Uvicorn. При ошибке миграции запуск прерывается. Подробности доступны через `docker compose logs backend postgres seaweedfs`.

- Swagger UI доступен по адресу `http://127.0.0.1:8000/docs`. Проверка `/health` показывает состояние API, а `/health/ready` возвращает HTTP 503 при потере связи с БД.
- Порты привязаны к `127.0.0.1`. В новом `env.example` заданы `API_PORT=8000` и `DB_PORT=5433`. Внутри сети Compose база доступна по адресу `postgres:5432`.
- Каталоги `src`, `tests` и `alembic` подключены с локальной машины. Uvicorn перезагружает приложение при изменениях Python-файлов в `src`. После изменения зависимостей, Dockerfile или скрипта запуска пересоберите образ.
- При запуске через Make контейнер использует UID и GID текущего пользователя. При прямом запуске Compose значения по умолчанию равны 1000. При необходимости задайте `LOCAL_UID` и `LOCAL_GID` в `.env` по выводу `id -u` и `id -g`.

### Управление через Make

| Команда | Действие |
|---|---|
| `make build` | Собирает образ и запускает проект с выводом логов в терминал. |
| `make up` | Запускает готовые образы в фоне без пересборки и ждёт готовности API. |
| `make stop` | Останавливает контейнеры. |
| `make down` | Удаляет контейнеры и сеть проекта, сохраняя образы и тома PostgreSQL и SeaweedFS. |
| `make logs` | Показывает логи сервисов. |
| `make makemigration` | Создаёт ревизию Alembic в локальном каталоге миграций. Проверьте её перед применением. |
| `make migrate` | Применяет новые миграции без перезапуска приложения. |
| `make test`, `make lint`, `make format` | Запускают тесты, проверку и форматирование в работающем `backend`. |
| `make test-integration` | Проверяет PostgreSQL и загрузку, версии и удаление в SeaweedFS на временных данных. |
| `make shell`, `make db` | Открывают Bash в `backend` или psql в `postgres`. |

## Конфигурация и запуск API на хосте

Из корня проекта можно запустить PostgreSQL и SeaweedFS в Docker, а API — через uv и Python 3.12+. Остановите контейнер `backend`, если он занимает тот же порт.

```bash
cp -n env.example .env
docker compose up --wait postgres seaweedfs
uv sync --locked
uv run --locked alembic upgrade head
uv run --locked docwatcher
```

Команда `docwatcher` слушает `127.0.0.1`. Адрес можно изменить параметром `--host`. Вне Compose миграции применяются отдельной командой. Для полностью локального запуска укажите в `.env` подключение к собственным PostgreSQL и SeaweedFS и пропустите шаг с Docker.

Pydantic Settings читает `.env` из текущего каталога. Переменные процесса имеют приоритет. API, Alembic и скрипт запуска используют одну конфигурацию.

| Переменные | Назначение |
|---|---|
| `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER`, `DB_PASSWORD` | Обязательные параметры подключения. Для хоста из примера используется `localhost:5433`, в контейнере — `postgres:5432`. |
| `APP_ENV` | Имя окружения для логов. Допустимы `development` (по умолчанию), `testing`, `production`. |
| `API_PORT` | Порт API на хосте, по умолчанию 8000. |
| `LOG_LEVEL` | Минимальный уровень логов запросов. Допустимы `DEBUG`, `INFO` (по умолчанию), `WARNING`, `ERROR`, `CRITICAL`. |

### Запросы, ошибки и транзакции

В ответе API возвращается `X-Request-ID`. Клиент может передать свой идентификатор длиной до 64 символов из латинских букв, цифр, точек, дефисов и подчёркиваний. При отсутствии или неверном формате сервер создаёт новый. Его можно найти в JSON-логе вместе с HTTP-методом, шаблоном маршрута, статусом и длительностью запроса.

Успешные проверки `/health` и `/health/ready` записываются только при `LOG_LEVEL=DEBUG`. Ошибки 5xx регистрируются на уровне ERROR. Для неожиданного исключения журнал содержит тип ошибки, место возникновения и до восьми кадров стека без исходного кода, значений локальных переменных и текста исключения. Используйте в `X-Request-ID` только несекретные идентификаторы.

Ошибки содержат `code`, `detail` и `request_id`. Для `HTTPException` сервер возвращает стандартное описание HTTP-статуса. Пользовательские сообщения задавайте как публичные константы подклассов `AppError` без данных из запроса и внутренних исключений. При недоступности PostgreSQL `/health` продолжает отвечать 200, а `/health/ready` возвращает 503 с кодом `database_unavailable`.

Для работы с БД в обработчиках используйте `SessionDep` из `docwatcher.database`. Зависимость открывает асинхронную сессию, фиксирует транзакцию до отправки успешного ответа, при исключении откатывает изменения и закрывает сессию. При остановке приложения освобождается пул соединений.

## Phase 2 — локальная работа с документами

В Compose SeaweedFS работает в режиме `weed mini`. Данные и метаданные хранятся в томе `seaweedfs_data`. На хост опубликован только S3 API. Бэкенд обращается к нему по адресу `http://seaweedfs:8333` и создаёт бакет при первой записи. В локальной среде используются административные ключи SeaweedFS. Замените тестовый секрет из `env.example` перед запуском.

| Переменная | Назначение |
|---|---|
| `S3_ENDPOINT_URL` | URL с протоколом для запуска Python на хосте. Локально — `http://127.0.0.1:8333`, для TLS укажите `https://`. |
| `S3_ACCESS_KEY`, `S3_SECRET_KEY` | Ключ доступа и секрет для SeaweedFS и клиента boto3. |
| `S3_BUCKET` | Бакет оригиналов, по умолчанию `documents`. |

### Перенос существующих оригиналов

Новый том пуст. Если в прежнем хранилище есть документы, остановите запись до смены сервиса. Сохраните резервные копии базы и старого тома. Запустите только SeaweedFS командой `docker compose up --wait seaweedfs`, оставив прежний S3-сервис доступным для чтения.

Настройте в rclone два S3-подключения `old` и `new` с адресами и ключами соответствующих сервисов. Для стандартного имени бакета используйте следующие команды.

```bash
rclone copy old:documents new:documents
rclone check --download old:documents new:documents
```

Сохраните пути объектов без изменений. PostgreSQL хранит их в `object_key` для каждой версии. После успешной проверки запустите `docker compose up --build --wait`. Не удаляйте старый том до проверки переноса.

### Работа с API

До внедрения JWT запросы в development и testing используют заголовки `X-Tenant-ID` и `X-User-ID`. Сервер проверяет членство и ограничивает выборку владельцем в указанной организации. Заголовки можно подменить, поэтому используйте только локальные тестовые данные и не публикуйте API в сети. В production доступ к документам закрыт.

Для пробы выполните в Bash из корня проекта после запуска Compose. Команды создают новую тестовую организацию и пользователя без пароля для входа.

```bash
read -r tenant user < <(docker compose exec -T postgres sh -c 'psql -At -F " " -U "$POSTGRES_USER" -d "$POSTGRES_DB" -q' <<'SQL'
WITH t AS (
  INSERT INTO tenants (id, name) VALUES (gen_random_uuid(), 'Demo') RETURNING id
), u AS (
  INSERT INTO users (id, email, password_hash)
  VALUES (gen_random_uuid(), gen_random_uuid()::text || '@example.org', '!') RETURNING id
)
INSERT INTO memberships (tenant_id, user_id, role)
SELECT t.id, u.id, 'owner' FROM t, u RETURNING tenant_id, user_id;
SQL
)
headers=(-H "X-Tenant-ID: $tenant" -H "X-User-ID: $user")
url=http://127.0.0.1:8000/api/v1/documents
printf 'Пример текста' | curl -fsS "${headers[@]}" -F 'file=@-;filename=example.txt' "$url"
curl -fsS "${headers[@]}" "$url?limit=20&offset=0"
```

Сохраните `document_id` из ответа загрузки. Лимит файла 20 МиБ проверяется после разбора multipart. Для TXT проверяется UTF-8, для PDF сигнатура, для DOCX наличие основных частей архива. Полный разбор содержимого относится к Phase 3.

| Метод и путь относительно `/api/v1/documents` | Результат |
|---|---|
| `POST` | Первая версия, SHA-256 и статус `uploaded`. Поле формы `file`. |
| `POST /{document_id}/versions` | Следующая версия из поля `file`. |
| `GET` | Список от новых к старым, параметры `limit` (1–100) и `offset`. |
| `GET /{document_id}` | Карточка со статусами всех версий, начиная с последней. |
| `DELETE /{document_id}` | Скрывает документ и удаляет оригиналы и записи. После 503 повторите DELETE с тем же ID. |

Запись в S3 и COMMIT PostgreSQL выполняются отдельно. При ошибке загрузки сервис проверяет наличие версии в БД перед очисткой объекта. При аварийном завершении процесса или недоступности БД возможны оставшиеся файлы. Автоматическая сверка хранилища пока отсутствует.

## Проверки перед коммитом

Для каждого нового клона один раз выполните `make hooks-install` из корня проекта. Понадобятся Git, uv и Make. Команда установит хук в локальный `.git`. Все проверки выполняются на хосте с версиями из `uv.lock`. Docker и запущенная база не нужны.

- Ruff проверяет код и форматирует добавленные в индекс Python-файлы. Black проверяет форматирование. Оба используют длину строки 100. Ревизии в `alembic/versions/` форматирует Black при генерации через Alembic.
- mypy проверяет `src`, `tests` и `alembic/env.py`, а pytest запускает тесты без внешних сервисов при каждом коммите. Тесты PostgreSQL запускаются отдельно.
- `make hooks` запускает проверки по всему репозиторию вручную.

При ошибке коммит прерывается. Если Ruff изменил форматирование, проверьте изменения и добавьте их в индекс повторно. Для форматирования используйте `uv run --locked ruff format src tests alembic/env.py` или `uv run --locked black -l 100 alembic/versions` для миграций. Проверьте изменения, добавьте исправленные файлы через `git add` и повторите коммит.

## Проверка схемы и интеграционные тесты

После запуска Compose выполните `docker compose exec backend alembic check` и `make test-integration`. Тесты используют временную таблицу для проверки фиксации и отката транзакций, включая ошибку на этапе COMMIT. Также проверяются недоступность БД и закрытие соединения при остановке приложения. Пользовательские записи остаются без изменений.

Для проверки с хоста укажите в `.env` тестовый экземпляр SeaweedFS и отдельную базу PostgreSQL с применёнными миграциями и выполните команды ниже. Первая проверяет соответствие схемы ORM-моделям, вторая запускает все тесты, включая PostgreSQL.

```bash
uv run --locked alembic check
APP_ENV=testing RUN_POSTGRES_TESTS=1 RUN_STORAGE_TESTS=1 uv run --locked pytest -q
```

## 1. Описание проекта

Разработать Enterprise RAG Platform — корпоративную платформу для загрузки, обработки, индексации и интеллектуального поиска по внутренним документам компании с использованием Large Language Models (LLM).

Система должна позволять пользователям загружать документы, задавать вопросы на естественном языке и получать ответы, основанные исключительно на информации из загруженной корпоративной базы знаний.

Каждый ответ должен содержать ссылки на исходные документы и конкретные страницы или фрагменты, на основании которых был сформирован ответ.

Проект ориентирован на production-подход: асинхронная обработка, масштабируемость, отказоустойчивость, безопасность, мониторинг, тестирование и поддержка нескольких организаций (multi-tenancy).

Это не просто чат-бот с подключённой LLM, а полноценная backend-платформа для корпоративного AI-поиска.

## 2. Основные бизнес-сценарии

1. Пользователь загружает PDF, DOCX или TXT.
2. Система сохраняет оригинальный документ.
3. Документ отправляется в очередь на асинхронную обработку.
4. Worker извлекает текст, очищает его и разбивает на фрагменты (chunks).
5. Для каждого chunk генерируется embedding.
6. Embeddings и метаданные сохраняются в векторную базу Qdrant.
7. Пользователь задаёт вопрос на естественном языке.
8. Система выполняет поиск релевантных фрагментов.
9. Результаты проходят дополнительное ранжирование.
10. LLM формирует ответ на основании найденного контекста.
11. Пользователь получает ответ с цитатами и ссылками на источники.

Если в документах нет необходимой информации, система должна сообщать об этом, а не придумывать ответ.

## 3. Технологический стек

### Backend
- Python 3.12+
- FastAPI
- Pydantic v2
- pydantic-settings
- SQLAlchemy 2.0
- Alembic
- asyncpg

### Хранение данных
- PostgreSQL — основная реляционная БД.
- Qdrant — векторная база данных для хранения embeddings и выполнения similarity search.
- SeaweedFS — S3-compatible Object Storage для хранения оригинальных документов.

### Асинхронная обработка
- RabbitMQ — брокер сообщений.
- Отдельные Worker-процессы для обработки документов.
- Redis — кэширование и вспомогательные задачи.

### AI / ML
Планируется полностью локальная обработка. Ключ OpenAI не нужен. При недоступности модели система не должна отправлять данные внешним AI-провайдерам. Веса скачиваются один раз и хранятся вне репозитория.

- Phase 4 — [intfloat/multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small) на CPU. Для запросов используем префикс `query: `, для фрагментов — `passage: `, включая русскоязычные тексты. Лимит в 512 токенов включает префикс и специальные токены. В Qdrant храним нормализованные векторы размерности 384 и используем косинусное сходство. При смене модели пересоздаём индекс и обновляем кэш.
- Phase 5 — [Qwen3-8B](https://huggingface.co/Qwen/Qwen3-8B-GGUF) в формате GGUF Q4_K_M через локальный HTTP-сервер llama.cpp с Vulkan. Стартовые настройки для RX 6600 8 ГБ — окно 4096 токенов на запрос вместе с ответом, один одновременный запрос. Производительность предстоит проверить.
- Phase 6 — локальное повторное ранжирование на CPU с помощью `cross-encoder/mmarco-mMiniLMv2-L12-H384-v1`.
- LangChain — интеграция с LLM и отдельными компонентами RAG, где это оправдано.
- Поддержка возможности замены LLM и embedding providers через абстракции.

Важно: не прятать всю реализацию RAG за LangChain. Основные этапы retrieval pipeline должны быть понятны, контролируемы и тестируемы.

### Тестирование
- Pytest
- pytest-asyncio
- HTTPX
- Integration tests
- Unit tests

### Инфраструктура и мониторинг
- Docker
- Docker Compose
- Prometheus
- Grafana
- Langfuse
- Structured logging

## 4. Архитектура приложения

Приложение должно быть разделено на независимые логические слои.

### API Layer
Отвечает за HTTP-запросы, валидацию входных данных, авторизацию и формирование ответов.

### Service Layer
Содержит бизнес-логику:
- DocumentService
- IngestionService
- EmbeddingService
- RetrievalService
- RAGService
- ChatService

### Repository Layer
Отвечает за работу с PostgreSQL и инкапсулирует запросы к базе данных.

### Infrastructure Layer
Интеграции с внешними системами:
- PostgreSQL
- Qdrant
- RabbitMQ
- Redis
- SeaweedFS
- LLM providers

### Worker Layer
Отдельные процессы для асинхронной обработки документов.

## 5. Основные функциональные модули

### 5.1. Authentication & Authorization

- Регистрация и аутентификация пользователей.
- JWT access/refresh tokens.
- Роли пользователей.
- Разграничение доступа к документам.
- Multi-tenancy: данные разных организаций должны быть изолированы.

### 5.2. Document Management

Поддерживаемые форматы:
- PDF
- DOCX
- TXT

Функциональность:
- Загрузка документов.
- Получение списка документов.
- Получение информации о документе.
- Удаление документов.
- Получение статуса обработки.
- Повторная индексация.
- Контроль версий документов.

Оригинальные файлы хранятся в SeaweedFS, метаданные и статусы — в PostgreSQL.

### 5.3. Document Ingestion Pipeline

Обработка документов должна происходить асинхронно.

Последовательность:

1. Получение документа через API.
2. Сохранение файла в SeaweedFS.
3. Создание записи документа в PostgreSQL.
4. Публикация задачи в RabbitMQ.
5. Получение задачи Worker-процессом.
6. Извлечение текста.
7. Разбиение текста на chunks.
8. Генерация embeddings.
9. Сохранение векторов в Qdrant.
10. Обновление статуса документа.

Статусы обработки:
- uploaded
- pending
- processing
- chunking
- embedding
- indexed
- failed

Необходимо предусмотреть:
- Retry с exponential backoff.
- Dead Letter Queue.
- Идемпотентность обработки.
- Обработку частичных ошибок.
- Возможность повторной индексации.
- Контроль дублирования задач.
- Сохранение информации об ошибках.
- Transactional Outbox для надёжной публикации сообщений.

### 5.4. Chunking

Реализовать механизм разделения документов на фрагменты.

Предусмотреть:
- Настраиваемый размер chunk.
- Overlap между chunks.
- Сохранение метаданных.
- Сохранение номера страницы.
- Сохранение позиции фрагмента в исходном документе.
- Стабильные идентификаторы chunks.
- Возможность в будущем использовать разные стратегии chunking.

Каждый chunk должен содержать:
- document_id
- tenant_id
- chunk_index
- content
- page_number
- metadata
- content_hash

### 5.5. Embedding Service

Отдельный сервис для генерации embeddings.

Требования:
- Абстракция над embedding provider.
- Возможность замены модели.
- Batch processing.
- Повтор при временных сбоях локального сервиса.
- Ограничение числа параллельных запросов.
- Контроль размерности embeddings.
- Кэширование embeddings на основе content hash и версии модели.

### 5.6. Vector Search

Использовать Qdrant.

Реализовать:
- Сохранение embeddings.
- Semantic search.
- Поиск с фильтрацией по tenant_id.
- Фильтрацию по document_id.
- Фильтрацию по метаданным.
- Настройку top_k.
- Удаление векторов документа.
- Повторную индексацию.

### 5.7. Advanced Retrieval

Реализовать расширенный retrieval pipeline:

1. Query preprocessing.
2. Query rewriting.
3. Semantic search.
4. Keyword search.
5. Hybrid search.
6. Reciprocal Rank Fusion.
7. Cross-Encoder Reranking.
8. Context construction.

Все этапы должны быть отдельными компонентами, чтобы их можно было независимо тестировать и заменять.

### 5.8. RAG Service

Основной сервис формирования ответов.

Pipeline:

1. Получить вопрос пользователя.
2. Проверить права доступа.
3. Выполнить retrieval.
4. Получить релевантные chunks.
5. Выполнить reranking.
6. Сформировать контекст для LLM.
7. Передать вопрос и контекст в LLM.
8. Получить ответ.
9. Сформировать список источников.
10. Вернуть ответ пользователю.

Требования:
- Ответы только на основе предоставленного контекста.
- Запрет на выдумывание источников.
- Возможность отказа от ответа при недостаточном контексте.
- Цитирование исходных документов.
- Сохранение истории диалогов.
- Поддержка streaming responses в будущем.

### 5.9. Evaluation

Реализовать механизм оценки качества RAG.

Метрики:
- Recall@K
- Precision@K
- MRR
- Faithfulness
- Answer Relevancy
- Context Precision
- Context Recall

Использовать RAGAS там, где это оправдано.

Предусмотреть отдельный evaluation dataset с вопросами, эталонными ответами и релевантными источниками.

### 5.10. Observability

Реализовать:
- Structured logging.
- Correlation ID.
- Измерение времени выполнения запросов.
- Мониторинг Worker.
- Мониторинг очередей.
- Метрики локального сервера LLM.
- Token usage.
- Количество embeddings.
- Время обработки документов.
- Langfuse для трассировки LLM и RAG pipeline.
- Prometheus и Grafana для системных метрик.

## 6. Предполагаемая структура проекта

```text
enterprise-rag-platform/
├── app/
│   ├── api/
│   │   └── v1/
│   │       ├── endpoints/
│   │       └── router.py
│   ├── core/
│   │   ├── config.py
│   │   ├── security.py
│   │   └── logging.py
│   ├── db/
│   │   ├── base.py
│   │   └── session.py
│   ├── models/
│   ├── schemas/
│   ├── repositories/
│   ├── services/
│   │   ├── document/
│   │   ├── ingestion/
│   │   ├── embedding/
│   │   ├── retrieval/
│   │   └── rag/
│   ├── infrastructure/
│   │   ├── storage/
│   │   ├── vector_store/
│   │   ├── messaging/
│   │   ├── cache/
│   │   └── llm/
│   ├── workers/
│   └── main.py
├── tests/
│   ├── unit/
│   ├── integration/
│   └── e2e/
├── alembic/
├── Dockerfile.dev
├── entrypoint.sh
├── monitoring/
├── scripts/
├── env.example
├── .gitignore
├── docker-compose.yml
├── pyproject.toml
└── README.md
```

Структура может корректироваться по мере развития проекта, если это улучшает архитектуру и не приводит к избыточной сложности.

## 7. Архитектурные требования

1. Использовать асинхронный подход там, где он действительно оправдан.
2. Не смешивать бизнес-логику с HTTP-обработчиками.
3. Использовать Dependency Injection.
4. Соблюдать SOLID и DRY без излишнего усложнения.
5. Не создавать огромные классы и универсальные модули на все случаи жизни.
6. Использовать type hints.
7. Предусмотреть корректное управление жизненным циклом подключений.
8. Все секреты получать из переменных окружения.
9. Не хранить бинарные документы в PostgreSQL.
10. Не выполнять тяжёлую обработку документов непосредственно в HTTP-запросах.
11. Учитывать at-least-once delivery RabbitMQ.
12. Обеспечить идемпотентность операций индексации.
13. Предусмотреть изоляцию данных между tenant.
14. Покрывать ключевую бизнес-логику тестами.

## 8. API — предварительный список

### Health
- GET /health
- GET /health/ready

### Authentication
- POST /api/v1/auth/register
- POST /api/v1/auth/login
- POST /api/v1/auth/refresh

### Documents
- POST /api/v1/documents
- POST /api/v1/documents/{document_id}/versions
- GET /api/v1/documents
- GET /api/v1/documents/{document_id}
- DELETE /api/v1/documents/{document_id}
- POST /api/v1/documents/{document_id}/reindex (после подключения индексации)

### Chat
- POST /api/v1/chat/completions
- GET /api/v1/chat/history

### Evaluation
- POST /api/v1/evaluation/run
- GET /api/v1/evaluation/results

## 9. Этапы разработки

Разрабатывать проект последовательно.

### Phase 1 — Foundation
- Инициализация проекта.
- FastAPI.
- PostgreSQL.
- SQLAlchemy.
- Alembic.
- Docker Compose.
- Конфигурация.
- Health checks.

### Phase 2 — Document Management
- Модели и миграции.
- SeaweedFS.
- Загрузка и хранение файлов.
- API управления документами.

### Phase 3 — Ingestion Pipeline
- RabbitMQ.
- Worker.
- Извлечение текста.
- Chunking.
- Статусы обработки.
- Retry и DLQ.

### Phase 4 — Embeddings & Vector Database
- Embedding provider.
- Qdrant.
- Генерация embeddings.
- Индексация chunks.
- Идемпотентность.

### Phase 5 — Basic RAG
- Semantic search.
- Context construction.
- LLM integration.
- Генерация ответов.
- Источники и цитаты.

### Phase 6 — Advanced RAG
- Hybrid search.
- Query rewriting.
- Reranking.
- Metadata filtering.
- Защита от hallucinations.

### Phase 7 — Production Features
- Authentication.
- Authorization.
- Multi-tenancy.
- ACL.
- Observability.
- Langfuse.
- Prometheus.
- Grafana.

### Phase 8 — Evaluation & Release
- Evaluation dataset.
- RAG metrics.
- Unit и integration tests.
- E2E tests.
- CI/CD.
- Документация.
- Финальная сборка Docker Compose.

## 10. Правила разработки

Не пытаться реализовать все модули одновременно.

На первом этапе необходимо создать только Foundation.

После этого двигаться последовательно по Phase 1–8.

Для каждого этапа:
- Сначала определить архитектурное решение.
- Реализовать минимально необходимый функционал.
- Добавить тесты.
- Проверить запуск через Docker Compose.
- Обновить README.
- Не оставлять неработающие заглушки, выдавая их за готовый функционал.

Если функциональность ещё не реализована, явно обозначать её как TODO.

Не добавлять зависимости без необходимости.

Не использовать устаревшие API библиотек.

При выборе между простой и чрезмерно сложной архитектурой отдавать предпочтение простому production-ready решению.

## 11. Цель проекта

В результате получить полноценную Enterprise RAG Platform, демонстрирующую навыки Middle Applied AI Engineer:

- Backend engineering.
- Асинхронная архитектура.
- Работа с очередями.
- PostgreSQL и SQL.
- Vector databases.
- Embeddings.
- LLM integration.
- RAG architecture.
- Advanced retrieval.
- Evaluation.
- Production deployment.
- Observability.
- Testing.
