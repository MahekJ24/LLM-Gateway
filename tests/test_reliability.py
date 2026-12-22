"""Deterministic retry guidance and circuit transitions."""

from email.utils import formatdate

import pytest
from pydantic import ValidationError

from llm_gateway.config import Settings


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        (None, 0),
        ("5", 5),
        ("-1", 0),
        ("nan", 0),
        ("bad", 0),
        (formatdate(1010, usegmt=True), 10),
        (formatdate(990, usegmt=True), 0),
    ],
)
def test_guidance(value: str | None, seconds: float) -> None:
    from llm_gateway.reliability import retry_after

    assert retry_after(value, 1000) == seconds


def test_exponential_delay() -> None:
    from llm_gateway.reliability import delay

    assert [delay(n, 0) for n in range(3)] == [0.25, 0.5, 1]
    assert delay(1, 12) == 12


def test_one_probe_and_recovery() -> None:
    from llm_gateway.reliability import Circuit

    breaker = Circuit(threshold=3, cooldown=30)
    for now in range(3):
        assert breaker.acquire(now)
        breaker.failure(now)
    assert not breaker.acquire(31)
    assert breaker.acquire(32)
    assert not breaker.acquire(32)
    breaker.failure(33)
    assert not breaker.acquire(62)
    assert breaker.acquire(63)
    breaker.success()
    assert breaker.acquire(64)


def test_bounded_retry_settings() -> None:
    base = {"database_url": "postgresql+asyncpg://localhost/test"}
    settings = Settings.model_validate(base)
    assert settings.max_retries == 0
    assert settings.request_timeout > 0 and settings.attempt_timeout > 0
    assert Settings.model_validate({**base, "max_retries": 3}).max_retries == 3
    for name, value in (
        ("max_retries", -1),
        ("max_retries", 4),
        ("attempt_timeout", 0),
        ("request_timeout", 0),
        ("attempt_timeout", float("inf")),
        ("request_timeout", float("nan")),
    ):
        with pytest.raises(ValidationError):
            Settings.model_validate({**base, name: value})


def test_cooldown_survives_older_success_and_expires() -> None:
    from llm_gateway.reliability import Circuit

    c = Circuit()
    assert c.acquire(0)
    older = c.generation
    assert c.acquire(1)
    c.failure(2, 12)
    assert older != c.generation
    assert not c.acquire(13)
    assert c.acquire(14)
    c.success()
    c.failure(20, float("inf"))
    assert not c.acquire(21)
    assert c.acquire(20 + 86400)
