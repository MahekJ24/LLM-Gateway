import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport, Request, Response
from sqlalchemy import text

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import register


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


async def test_scoped_keys(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def offline(self: AsyncHTTPTransport, request: Request) -> Response:
        pytest.fail("Restricted key reached provider")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", offline)
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        alias = "audit" + uuid4().hex
        await register(factory, "ollama", alias, alias)
        blocked = "ollama/" + alias

        async def owner() -> dict[str, str]:
            secret = await create_owner(
                factory,
                uuid4().hex + "@example.com",
                uuid4().hex,
                ("mock/echo", blocked),
            )
            login = await client.post("/manage/login", json={"secret": secret})
            return bearer(login.json()["token"])

        admin, foreign = await owner(), await owner()
        client.headers.update(admin)
        body = {"name": uuid4().hex, "automatic": True, "models": ["mock/echo"]}
        created = await client.post("/manage/apps", json=body)
        path = "/manage/apps/" + created.json()["id"]
        keys = path + "/keys"
        now = datetime.now(UTC)
        options = {
            "name": "restricted",
            "models": ["mock/echo"],
            "scopes": ["inference"],
            "expires_at": (now + timedelta(hours=1)).isoformat(),
            "max_requests": 10,
        }
        result = await client.post(keys, json=options)
        assert result.status_code == 200
        key = result.json()["key"]
        kid = result.json()["id"]
        assert (
            await client.post(keys, headers=foreign, json=options)
        ).status_code == 404
        assert (
            await client.delete(keys + "/" + kid, headers=foreign)
        ).status_code == 404
        assert (
            await client.post(keys, headers=bearer(key), json=options)
        ).status_code == 401
        change: Mapping[str, object]
        for change in (
            {"models": [blocked]},
            {"models": []},
            {"scopes": ["admin"]},
            {"scopes": []},
            {"scopes": ["evaluation"]},
            {"max_requests": 0},
            {"max_requests": True},
            {"expires_at": (now - timedelta(hours=1)).isoformat()},
        ):
            assert (
                await client.post(keys, json={**options, **change})
            ).status_code in (400, 403)

        async def chat(token: str, model: str) -> int:
            response = await client.post(
                "/v1/chat/completions",
                headers=bearer(token),
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "test"}],
                },
            )
            return response.status_code

        assert await chat(key, "mock/echo") == 200
        expanded = {**body, "models": [blocked, "mock/echo"]}
        assert (await client.put(path, json=expanded)).status_code == 200
        for selector in (alias, blocked):
            assert await chat(key, selector) == 403
        assert await chat(key, "auto") == 200
        reports = {
            "/v1/requests": "requests",
            "/v1/usage": "usage",
            "/v1/usage/daily": "usage",
        }
        for scope in ("inference", "usage", "requests"):
            issued = await client.post(keys, json={**options, "scopes": [scope]})
            assert issued.status_code == 200
            scoped = issued.json()["key"]
            assert await chat(scoped, "mock/echo") == (
                200 if scope == "inference" else 403
            )
            for route, required in reports.items():
                res = await client.get(route, headers=bearer(scoped))
                assert res.status_code == (200 if scope == required else 403)
        overlap = {"overlap_seconds": 60}
        rotate = keys + "/" + kid + "/rotate"
        assert (
            await client.post(rotate, headers=foreign, json=overlap)
        ).status_code == 404
        rotated = await client.post(rotate, json=overlap)
        assert rotated.status_code == 200
        replacement = rotated.json()["key"]
        assert replacement != key
        assert await chat(replacement, blocked) == 403
        assert await chat(replacement, "auto") == 200
        assert (
            await client.get("/v1/requests", headers=bearer(replacement))
        ).status_code == 403
        limited = await client.post(keys, json={**options, "max_requests": 1})
        assert limited.status_code == 200
        single = limited.json()["key"]
        successor = await client.post(
            keys + "/" + limited.json()["id"] + "/rotate", json=overlap
        )
        assert successor.status_code == 200
        new_single = successor.json()["key"]
        outcomes = await asyncio.gather(
            chat(single, "mock/echo"), chat(new_single, "mock/echo")
        )
        assert sorted(outcomes) == [200, 429]
        assert await chat(single, "mock/echo") == 429
        assert await chat(new_single, "mock/echo") == 429
        assert (await client.post(rotate, json=overlap)).status_code == 409
        successor_id = rotated.json()["id"]
        assert (
            await client.post(
                keys + "/" + successor_id + "/rotate", headers=foreign, json=overlap
            )
        ).status_code == 404
        assert (
            await client.put(path, json={**body, "models": [blocked]})
        ).status_code == 200
        assert await chat(replacement, "mock/echo") == 403
        assert await chat(replacement, "auto") == 403
        assert (await client.put(path, json=expanded)).status_code == 200
        assert await chat(replacement, blocked) == 403
        assert await chat(replacement, "mock/echo") == 200
        async with factory.begin() as s:
            expiry = await s.scalar(
                text(
                    "SELECT expires_at FROM config.api_keys WHERE public_id::text=:id"
                ),
                {"id": successor_id},
            )
            assert expiry == now + timedelta(hours=1)
            await s.execute(
                text(
                    "UPDATE config.api_keys SET expires_at=now()-interval '1 second' WHERE public_id::text=:id"
                ),
                {"id": successor_id},
            )
        assert await chat(replacement, "mock/echo") == 401
        assert (
            await client.post(keys + "/" + successor_id + "/rotate", json=overlap)
        ).status_code == 409
