from typing import Annotated, Literal

from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field, PositiveInt, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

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
    s3: S3Settings | None = None
    app_env: Literal["development", "testing", "production"] = "development"
    api_port: Port = 8000
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
