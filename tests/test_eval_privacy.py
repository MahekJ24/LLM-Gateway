from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport, Request, Response

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import register


async def test_eval_privacy(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    async def offline(self: AsyncHTTPTransport, request: Request) -> Response:
        pytest.fail("Local evaluation must not send external requests")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", offline)
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        alias = "eval" + uuid4().hex
        await register(app.state.sessions, "gemini", alias, alias)
        hosted = "gemini/" + alias

        async def owner() -> tuple[dict[str, str], str]:
            secret = await create_owner(
                app.state.sessions,
                uuid4().hex + "@example.com",
                uuid4().hex,
                ("mock/echo", hosted),
            )
            login = await client.post("/manage/login", json={"secret": secret})
            auth = {"Authorization": "Bearer " + login.json()["token"]}
            result = await client.post(
                "/manage/apps",
                headers=auth,
                json={
                    "name": uuid4().hex,
                    "models": ["mock/echo", hosted],
                    "policy": "flexible",
                    "automatic": True,
                    "cross_provider": True,
                },
            )
            assert result.status_code == 200
            return auth, "/manage/apps/" + result.json()["id"]

        auth, path = await owner()
        other, foreign = await owner()
        client.headers.update(auth)
        prompt, expected = uuid4().hex, uuid4().hex
        private_metadata = uuid4().hex
        payload = {
            "name": uuid4().hex,
            "cases": [
                {
                    "id": "case1",
                    "prompt": prompt,
                    "expected": expected,
                    "evaluator": "exact",
                    "metadata": {"private": private_metadata},
                }
            ],
        }
        created = await client.post(path + "/datasets", json=payload)
        assert created.status_code == 200
        dataset = created.json()["id"]
        assert created.json()["version"] == 1
        listing = await client.get(path + "/datasets")
        assert [r["id"] for r in listing.json()] == [dataset]
        export = f"/datasets/{dataset}/export"
        result = await client.get(path + export)
        assert result.status_code == 200
        assert prompt in result.text and expected in result.text
        for target in (path, foreign):
            assert (await client.get(target + export, headers=other)).status_code == 404
        run = {"dataset_id": dataset, "models": ["mock/echo"]}
        assert (
            await client.post(foreign + "/runs", headers=other, json=run)
        ).status_code == 404
        assert (
            await client.post(path + "/runs", json={**run, "models": ["auto"]})
        ).status_code in (400, 403)
        denied = await client.post(
            path + "/runs", json={**run, "models": [hosted], "confirm_hosted": True}
        )
        assert denied.status_code in (400, 403)
        opted = await client.post(
            path + "/datasets", json={**payload, "allowed_providers": ["gemini"]}
        )
        assert opted.status_code == 200
        assert opted.json()["version"] == 2
        denied_again = await client.post(
            path + "/runs", json={"dataset_id": opted.json()["id"], "models": [hosted]}
        )
        assert denied_again.status_code == 403
        started = await client.post(path + "/runs", json=run)
        assert started.status_code == 200
        report = "/runs/" + started.json()["id"]
        result = await client.get(path + report)
        assert result.status_code == 200 and result.json()["status"] == "completed"
        for item in (created, listing, started, result):
            assert private_metadata not in item.text
            assert prompt not in item.text and expected not in item.text
        for target in (path, foreign):
            assert (await client.get(target + report, headers=other)).status_code == 404
