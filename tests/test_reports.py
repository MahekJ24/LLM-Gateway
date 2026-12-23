from uuid import uuid4

import httpx

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.registry import provision, revoke


async def test_reports(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        f = app.state.sessions
        for path in ("/v1/requests", "/v1/usage"):
            assert (await client.get(path)).status_code == 401
        key = await provision(f, uuid4().hex, ["demo"])
        marker = uuid4().hex
        client.headers["Authorization"] = "Bearer " + key
        r = await client.post(
            "/v1/chat/completions",
            json={"model": "demo", "messages": [{"role": "user", "content": marker}]},
        )
        assert r.status_code == 200
        history = await client.get("/v1/requests")
        assert history.json()["items"][0]["id"] == r.headers["X-Request-ID"]
        assert history.json()["items"][0]["estimated_usd"] is None
        assert (await client.get("/v1/requests?status=403")).json()["items"] == []
        assert (await client.get("/v1/requests?provider=gemini")).json()["items"] == []
        assert (await client.get("/v1/requests?model=mock/echo&status=200")).json()[
            "items"
        ]
        assert (await client.get("/v1/requests?status=999")).status_code == 400
        daily = await client.get("/v1/usage/daily")
        assert daily.json()[0]["requests"] == 1 and daily.json()[0]["attempts"] == 1
        usage = await client.get("/v1/usage?period=month")
        assert usage.json()[0]["unknown_costs"] == 1
        assert (await client.get("/v1/requests?cursor=invalid")).status_code == 400
        assert (await client.get("/v1/usage?period=invalid")).status_code == 400
        metrics = (await client.get("/metrics")).text
        assert "gateway_chat_seconds_count" in metrics
        assert "gateway_attempts_total{" in metrics
        for value in (marker, key, r.headers["X-Request-ID"]):
            assert value not in metrics
        for value in (marker, key):
            assert value not in history.text + usage.text
        await revoke(f, key)
        assert (await client.get("/v1/usage")).status_code == 401
