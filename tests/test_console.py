import re

import pytest
from httpx import ASGITransport, AsyncClient

from llm_gateway.config import Settings
from llm_gateway.main import create_app


@pytest.fixture
async def console() -> str:
    app = create_app(Settings(database_url="postgresql+asyncpg://127.0.0.1:1/test"))
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    return response.text


def test_console_navigation(console: str) -> None:
    for label in (
        "LLM Gateway",
        "Overview",
        "Requests over time",
        "Providers",
        "Evals",
        "API keys",
        "Settings",
        "Sample data",
        "New API key",
        "Services",
    ):
        assert label in console


def test_console_services(console: str) -> None:
    for path in ("/docs", "/metrics", "/health/live", "/health/ready"):
        assert path in console


def test_console_themes(console: str) -> None:
    for theme in ("Mint", "Indigo", "Amber"):
        assert theme in console


def test_console_self_contained(console: str) -> None:
    assert not re.search(
        r"""(?:src\s*=|href\s*=|@import|url\(|fetch\()\s*['"]?(?:https?:)?//""",
        console,
        re.IGNORECASE,
    )
