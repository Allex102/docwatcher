from typing import Annotated, Literal

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    PositiveInt,
    SecretStr,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CACHE_LIMIT = 4096
Port = Annotated[int, Field(ge=1, le=65535)]
NonEmpty = Annotated[str, Field(min_length=1, pattern=r"\S")]


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, frozen=True)

    host: NonEmpty
    port: Port
    user: NonEmpty
    password: SecretStr = Field(min_length=1)
    name: NonEmpty


class S3Settings(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True, frozen=True)

    endpoint_url: AnyHttpUrl
    access_key: SecretStr = Field(min_length=3)
    secret_key: SecretStr = Field(min_length=8)
    connect_timeout: PositiveInt = 3
    read_timeout: PositiveInt = 30
    max_pool_connections: PositiveInt = 10
    bucket: NonEmpty = "documents"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="_",
        env_nested_max_split=1,
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    db: DatabaseSettings
    kafka_bootstrap_servers: NonEmpty = "127.0.0.1:9092"
    qdrant_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:6333")
    qdrant_collection: str = Field(default="docwatcher_e5_v1", pattern=r"^[a-zA-Z0-9_-]+$")
    qdrant_timeout: PositiveInt = 30
    embedding_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8081")
    embedding_model: NonEmpty = "intfloat/multilingual-e5-small"
    embedding_timeout: PositiveInt = 120
    embedding_revision: NonEmpty = "main"
    embedding_batch_size: int = Field(default=8, ge=1, le=16)
    llm_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8080")
    llm_model: NonEmpty = "qwen3-8b"
    llm_timeout: PositiveInt = 120
    llm_context_size: int = Field(default=4096, ge=1024, le=131072)
    llm_max_tokens: PositiveInt = 512
    reranker_url: AnyHttpUrl = AnyHttpUrl("http://127.0.0.1:8082")
    reranker_timeout: int = Field(default=30, ge=1, le=300)
    rag_min_score: float = Field(default=0.8, ge=-1, le=1)
    ingestion_timeout: int = Field(default=120, ge=1, le=1800)
    parser_memory_mb: int = Field(default=512, ge=128, le=8192)
    chunk_size: int = Field(default=1000, ge=1, le=8192)
    chunk_overlap: int = Field(default=150, ge=0)
    s3: S3Settings | None = None
    app_env: Literal["development", "testing", "production"] = "development"
    api_port: Port = 8000
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    cache_limit: PositiveInt = DEFAULT_CACHE_LIMIT
    indexer_poll_seconds: PositiveInt = 5
    indexer_reconcile_seconds: PositiveInt = 900

    @property
    def model_version(self) -> str:
        return f"{self.embedding_model}@{self.embedding_revision}"

    @model_validator(mode="after")
    def check_overlap(self) -> "Settings":
        if self.chunk_overlap >= self.chunk_size:
            raise ValueError("CHUNK_OVERLAP must be smaller than CHUNK_SIZE")
        if self.llm_max_tokens + 512 > self.llm_context_size:
            raise ValueError("Reserve at least 512 tokens for the prompt")
        return self
