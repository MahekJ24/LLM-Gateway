import asyncio
import os
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response
from sqlalchemy import text

from llm_gateway import providers
from llm_gateway.config import Settings
from llm_gateway.contracts import ChatRequest
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


@pytest.mark.parametrize("level", ["workspace", "application", "key"])
@pytest.mark.parametrize("metric", ["rpm", "concurrency"])
async def test_traffic_boundaries(
    db_url: str, monkeypatch: pytest.MonkeyPatch, level: str, metric: str
) -> None:
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("Requires isolated TEST_REDIS_URL")
    app = create_app(
        Settings.model_validate({"database_url": db_url, "redis_url": url})
    )
    entered = asyncio.Event()
    release = asyncio.Event()
    original = providers.generate

    async def paused(
        provider: str,
        model: str,
        request: ChatRequest,
        client: AsyncClient,
        settings: Settings,
    ) -> providers.Completion:
        assert provider == "mock"
        if not entered.is_set() and metric == "concurrency":
            entered.set()
            await asyncio.wait_for(release.wait(), 10)
        return await original(provider, model, request, client, settings)

    monkeypatch.setattr(providers, "generate", paused)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions

        async def login() -> dict[str, str]:
            secret = await create_owner(
                factory, uuid4().hex + "@example.com", uuid4().hex
            )
            response = await client.post("/manage/login", json={"secret": secret})
            assert response.status_code == 200
            return bearer(response.json()["token"])

        owner, foreign = await login(), await login()
        client.headers.update(owner)
        ws = (await client.get("/manage/me")).json()["workspace_id"]

        async def application() -> str:
            result = await client.post(
                "/manage/apps", json={"name": uuid4().hex, "models": ["mock/echo"]}
            )
            assert result.status_code == 200
            return str(result.json()["id"])

        aid = await application()

        async def issue(app_id: str) -> dict[str, str]:
            result = await client.post(
                f"/manage/apps/{app_id}/keys", json={"name": "audit", "max_requests": 5}
            )
            assert result.status_code == 200
            return dict(result.json())

        first = await issue(aid)
        other = await issue(await application() if level == "workspace" else aid)
        kid = first["id"]
        target = {"workspace": ws, "application": aid, "key": kid}[level]
        route = f"/manage/traffic/{level}/{target}"
        assert (
            await client.put(route, headers=foreign, json={metric: 1})
        ).status_code in (403, 404)
        assert (await client.put(route, json={metric: 1})).status_code == 200

        async def chat(key: str) -> Response:
            return await client.post(
                "/v1/chat/completions",
                headers=bearer(key),
                json={
                    "model": "mock/echo",
                    "messages": [{"role": "user", "content": "ping"}],
                },
            )

        if metric == "rpm" and level == "workspace":
            exhausted = await issue(aid)
            async with factory.begin() as s:
                await s.execute(
                    text(
                        "UPDATE config.api_keys SET requests_used=max_requests WHERE public_id::text=:id"
                    ),
                    {"id": exhausted["id"]},
                )
            assert (await chat(exhausted["key"])).json()["error"][
                "code"
            ] == "key_quota_exhausted"
        if metric == "rpm" and level == "key":
            prior = app.state.redis
            try:
                app.state.redis = None
                denied = await chat(first["key"])
                assert (
                    denied.status_code == 503
                    and denied.json()["error"]["code"] == "traffic_unavailable"
                )
                assert (await chat(other["key"])).status_code == 200
            finally:
                app.state.redis = prior
        active = asyncio.create_task(chat(first["key"]))
        try:
            if metric == "concurrency":
                await asyncio.wait_for(entered.wait(), 5)
            else:
                assert (await active).status_code == 200
            rotated = await client.post(
                f"/manage/apps/{aid}/keys/{kid}/rotate", json={"overlap_seconds": 60}
            )
            assert rotated.status_code == 200
            successor = rotated.json()["key"]
            assert (await chat(successor)).status_code == 429
            assert (await chat(other["key"])).status_code == (
                200 if level == "key" else 429
            )
        finally:
            release.set()
            assert (await active).status_code == 200
        async with factory.begin() as s:
            assert (
                await s.scalar(
                    text(
                        "SELECT requests_used FROM config.api_keys WHERE public_id::text=:kid"
                    ),
                    {"kid": kid},
                )
                == 1
            )
        if metric == "concurrency":
            assert (await chat(successor)).status_code == 200

        if metric == "rpm" and level == "application":
            path = f"/manage/apps/{aid}"
            dataset = await client.post(
                path + "/datasets",
                json={
                    "name": "benchmark",
                    "cases": [
                        {
                            "id": "one",
                            "prompt": "ping",
                            "expected": "ping",
                            "evaluator": "exact",
                        }
                    ],
                },
            )
            started = await client.post(
                path + "/runs",
                json={"dataset_id": dataset.json()["id"], "models": ["mock/echo"]},
            )
            assert started.status_code == 200
            report = await client.get(path + "/runs/" + started.json()["id"])
            assert report.json()["results"][0]["error"] == "request_rate_limited"
