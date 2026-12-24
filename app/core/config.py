from functools import lru_cache
import os
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", extra="ignore", hide_input_in_errors=True
    )
    postgres_user: str = Field(min_length=1)
    postgres_db: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=1)
    postgres_target: Literal["local", "railway"] = "local"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(default=5433, ge=1, le=65535)
    enable_eval_endpoints: bool = False
    jwt_secret_key: SecretStr | None = None
    jwt_issuer: str = Field(default="tomatolive", min_length=1, max_length=128)
    jwt_audience: str = Field(default="tomatolive-api", min_length=1, max_length=128)
    jwt_access_ttl_seconds: int = Field(default=86400, ge=60, le=86400)

    payment_webhook_secret: SecretStr | None = None
    dispatch_radius_km: float = Field(default=5.0, gt=0, le=20000, allow_inf_nan=False)
    support_provider: Literal["disabled", "gemini"] = "disabled"
    support_gemini_rpm: int = Field(default=12, ge=1, le=12)
    support_gemini_rpd: int = Field(default=400, ge=1, le=400)
    support_gemini_model: Literal["gemini-3.1-flash-lite"] | None = None
    support_gemini_key: SecretStr | None = None
    support_timeout_seconds: float = Field(default=6, ge=1, le=15, allow_inf_nan=False)
    support_prep_seconds: int = Field(default=1200, ge=60, le=86400)
    support_assignment_seconds: int = Field(default=300, ge=60, le=86400)
    support_pickup_seconds: int = Field(default=600, ge=60, le=86400)
    support_delivery_seconds: int = Field(default=1800, ge=60, le=86400)

    @field_validator("jwt_secret_key", "payment_webhook_secret", "support_gemini_key",
                     "support_gemini_model", mode="before")
    @classmethod
    def empty_key(cls, value):
        return None if value == "" else value

    @model_validator(mode="after")
    def validate_settings(self):
        target = (self.postgres_host, self.postgres_port)
        if self.postgres_target == "railway":
            if target != ("tomatolive-db.railway.internal", 5432):
                raise ValueError("Expected the private TomatoLive PostgreSQL service")
            if any(os.getenv(key) for key in ("PGHOSTADDR", "PGSERVICE", "PGOPTIONS")):
                raise ValueError("Remove libpq connection overrides")
        elif target not in {("127.0.0.1", 5433), ("tomatolive-db", 5432)}:
            raise ValueError("Expected TomatoLive local or Compose address")
        if self.postgres_password.get_secret_value() == "replace_with_random_secret":
            raise ValueError("Replace the example password")
        if self.enable_eval_endpoints and not self.jwt_secret_key:
            raise ValueError("Evaluation requires a JWT signing key")
        if self.support_provider == "disabled" and self.support_gemini_key:
            raise ValueError("Remove the provider key when support is disabled")
        if self.support_provider == "gemini":
            if not self.support_gemini_model or not self.support_gemini_key:
                raise ValueError("Gemini support needs a model and independent API key")
            key = self.support_gemini_key.get_secret_value()
            if (not 16 <= len(key) <= 256 or not key.isascii() or not key.isprintable()
                    or " " in key or key.lower().startswith(("replace", "your_"))
                    or self.support_gemini_key in (self.jwt_secret_key, self.postgres_password,
                                                   self.payment_webhook_secret)):
                raise ValueError("Invalid or reused Gemini key")
        if self.payment_webhook_secret:
            secret = self.payment_webhook_secret.get_secret_value()
            if (len(secret.strip()) < 16 or secret.startswith("replace_")
                    or self.payment_webhook_secret in (self.jwt_secret_key, self.postgres_password)):
                raise ValueError("Use an independent webhook signing secret")
        if self.jwt_secret_key:
            key = self.jwt_secret_key.get_secret_value()
            if (len(key.strip().encode()) < 32 or key.startswith("replace_")
                    or key == self.postgres_password.get_secret_value()):
                raise ValueError("Use a separate random JWT key of at least 32 bytes")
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
            query={"sslmode": "require"} if self.postgres_target == "railway" else {},
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
