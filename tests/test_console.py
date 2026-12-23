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


def test_owner_controls(console: str) -> None:
    for label in (
        "Sign in",
        "Applications",
        "Create application",
        "Playground",
        "Sign out",
        "Workspace",
    ):
        assert label in console


async def test_playground_scope(db_url: str) -> None:
    from uuid import uuid4

    from llm_gateway.management import create_owner

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):

        async def signin() -> None:
            secret = await create_owner(
                app.state.sessions, uuid4().hex + "@example.com", "Sandbox"
            )
            client.headers["Authorization"] = (
                "Bearer "
                + (await client.post("/manage/login", json={"secret": secret})).json()[
                    "token"
                ]
            )

        await signin()
        app_id = (
            await client.post(
                "/manage/apps", json={"name": "Demo", "models": ["mock/echo"]}
            )
        ).json()["id"]
        url = "/manage/apps/" + app_id + "/play"
        body = {
            "model": "mock/echo",
            "messages": [{"role": "user", "content": "synthetic"}],
        }
        assert (await client.post(url, json=body)).json()["choices"][0]["message"][
            "content"
        ] == "synthetic"
        data = (await client.get("/manage/apps/" + app_id + "/overview")).json()
        assert (
            not data["keys"]
            and len(data["requests"]) == 1
            and "synthetic" not in str(data)
        )
        await signin()
        assert (await client.post(url, json=body)).status_code == 404


async def test_init_owner(
    db_url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import sys
    from uuid import uuid4

    from llm_gateway import cli

    monkeypatch.setenv("DATABASE_URL", db_url)
    monkeypatch.setattr(
        sys, "argv", ["gateway", "owner", uuid4().hex + "@example.com", "Demo"]
    )
    await cli.main()
    assert capsys.readouterr().out.strip().startswith("owner_")
