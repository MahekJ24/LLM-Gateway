import os
from typing import Self

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)
    database_url: SecretStr
    redis_url: SecretStr | None = None
    gemini_api_key: SecretStr | None = None
    credential_master_key: SecretStr | None = None

    @field_validator("credential_master_key")
    @classmethod
    def validate_master(cls, value: SecretStr | None) -> SecretStr | None:
        import base64

        if value is not None:
            raw = base64.b64decode(
                value.get_secret_value(), altchars=b"-_", validate=True
            )
            if len(raw) != 32:
                raise ValueError("Expected a base64-encoded 32-byte key")
        return value

    gemini_use_env_proxy: bool = False
    ollama_url: str = "http://127.0.0.1:11434"

    @field_validator("ollama_url")
    @classmethod
    def loopback(cls, value: str) -> str:
        import re

        match = re.fullmatch(
            r"http://(?:127\.0\.0\.1|localhost):([1-9][0-9]{0,4})/?", value
        )
        if not match or int(match[1]) > 65535:
            raise ValueError("Ollama requires an HTTP loopback address and port")
        return "http://127.0.0.1:" + match[1]

    max_owned_workspaces: int | None = Field(default=None, ge=1)
    max_workspace_apps: int | None = Field(default=None, ge=1)
    max_retries: int = Field(default=0, ge=0, le=3)
    attempt_timeout: float = Field(default=90, gt=0, le=300, allow_inf_nan=False)
    request_timeout: float = Field(default=90, gt=0, le=300, allow_inf_nan=False)
    pool_size: int = Field(default=5, gt=0)
    max_overflow: int = Field(default=5, ge=0)
    pool_timeout: float = Field(default=5, gt=0, allow_inf_nan=False)

    @field_validator("database_url")
    @classmethod
    def check_url(cls, value: SecretStr) -> SecretStr:
        try:
            url = make_url(value.get_secret_value())
            if (
                url.drivername == "postgresql+asyncpg"
                and url.host
                and url.database
                and not url.query
            ):
                return value
        except (ArgumentError, ValueError, TypeError):
            pass
        raise ValueError("Expected PostgreSQL asyncpg URL with host and database")

    @classmethod
    def from_env(cls) -> Self:
        return cls.model_validate(
            {
                key: os.environ[key.upper()]
                for key in cls.model_fields
                if key.upper() in os.environ
                and not (
                    key
                    in {
                        "max_owned_workspaces",
                        "max_workspace_apps",
                        "credential_master_key",
                    }
                    and os.environ[key.upper()] == ""
                )
            }
        )
