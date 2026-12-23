from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )
    postgres_user: str = Field(min_length=1)
    postgres_db: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=1)
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5433, ge=1, le=65535)

    @model_validator(mode="after")
    def validate_local_target(self):
        if (self.postgres_host, self.postgres_port) not in {
            ("127.0.0.1", 5433), ("tomatolive-db", 5432)
        }:
            raise ValueError("Expected TomatoLive local or Compose address")
        if self.postgres_password.get_secret_value() == "replace_with_random_secret":
            raise ValueError("Replace the example password")
        return self

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )
