from uuid import uuid4

import pytest
from pydantic import ValidationError


def test_secret_does_not_leak_in_configuration() -> None:
    from llm_gateway.config import Settings

    token = uuid4().hex
    url = f"postgresql+asyncpg://user:{token}@localhost/test"
    settings = Settings(database_url=url)
    assert settings.database_url.get_secret_value() == url
    assert token not in repr(settings)
    assert token not in settings.model_dump_json()


@pytest.mark.parametrize(
    "url", ["sqlite:///foo", "postgresql://localhost/db", "postgresql+asyncpg://", ""]
)
def test_invalid_database_url(url: str) -> None:
    from llm_gateway.config import Settings

    with pytest.raises(ValidationError):
        Settings(database_url=url)


def test_env_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    from llm_gateway.config import Settings

    url = "postgresql+asyncpg://localhost/test"
    monkeypatch.setenv("DATABASE_URL", url)
    assert Settings.from_env().database_url.get_secret_value() == url


def test_database_url_required(monkeypatch: pytest.MonkeyPatch) -> None:
    from llm_gateway.config import Settings

    monkeypatch.delenv("DATABASE_URL", raising=False)
    with pytest.raises(ValidationError):
        Settings.from_env()


def test_invalid_connection_secret_stays_private() -> None:
    from llm_gateway.config import Settings

    token = uuid4().hex
    with pytest.raises(ValidationError) as exc:
        Settings.model_validate(
            {"database_url": f"sqlite://user:{token}@localhost/test"}
        )
    assert token not in str(exc.value)


@pytest.mark.parametrize(
    "key,value",
    [
        ("POOL_SIZE", "0"),
        ("MAX_OVERFLOW", "-1"),
        ("POOL_TIMEOUT", "0"),
        ("POOL_TIMEOUT", "inf"),
    ],
)
def test_invalid_pool_configuration(
    key: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_gateway.config import Settings

    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost/test")
    monkeypatch.setenv(key, value)
    with pytest.raises(ValidationError):
        Settings.from_env()


@pytest.mark.parametrize(
    "destination",
    [
        "https://example.invalid",
        "http://127.0.0.1.example.invalid:11434",
        "http://127.0.0.1@example.invalid",
    ],
)
def test_reject_untrusted_ollama_destination(destination: str) -> None:
    from llm_gateway.config import Settings

    with pytest.raises(ValidationError):
        Settings.model_validate(
            {
                "database_url": "postgresql+asyncpg://localhost/test",
                "ollama_url": destination,
            }
        )
