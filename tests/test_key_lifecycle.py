import asyncio
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


async def test_key_lifecycle(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c,
    ):
        owner = await create_owner(
            app.state.sessions, uuid4().hex + "@example.com", "workspace"
        )
        c.headers["Authorization"] = (
            "Bearer "
            + (await c.post("/manage/login", json={"secret": owner})).json()["token"]
        )
        aid = (
            await c.post("/manage/apps", json={"name": "chat", "models": ["mock/echo"]})
        ).json()["id"]
        path = f"/manage/apps/{aid}/keys"

        async def use(key: str, model: str = "mock/echo") -> int:
            result = await c.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer " + key},
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "hello"}],
                },
            )
            return result.status_code

        invalid: Mapping[str, object]
        for invalid in (
            {"expires_at": "2020-01-01T00:00:00Z"},
            {"expires_at": "2099-01-01T00:00:00"},
            {"scopes": []},
            {"models": []},
            {"max_requests": 0},
        ):
            assert (
                await c.post(path, json={"name": "bad", **invalid})
            ).status_code == 400
        expiry = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
        r = await c.post(
            path,
            json={
                "name": "client",
                "max_requests": 4,
                "expires_at": expiry,
                "scopes": ["inference"],
            },
        )
        assert r.status_code == 200
        first = r.json()
        assert await use(first["key"], "unknown") == 403
        assert await use(first["key"]) == 200
        rotate = path + "/" + first["id"] + "/rotate"
        second = (await c.post(rotate, json={"overlap_seconds": 300})).json()
        assert second["key"] != first["key"]
        assert (await c.post(rotate, json={"overlap_seconds": 300})).status_code == 409
        assert await use(second["key"]) == 200
        codes = await asyncio.gather(*(use(k["key"]) for k in [first, second] * 4))
        assert sorted(codes) == [200] * 2 + [429] * 6
        rows = (await c.get(f"/manage/apps/{aid}/overview")).json()["keys"]
        assert len(rows) == 2
        for k in (first, second):
            meta = next(row for row in rows if row["id"] == k["id"])
            assert meta["last_used_at"] and meta["requests_used"] == 4
            assert k["key"].startswith(meta["prefix"]) and k["key"] not in str(rows)
            assert datetime.fromisoformat(meta["expires_at"]) <= datetime.fromisoformat(
                expiry
            )
        async with app.state.sessions.begin() as s:
            await s.execute(
                text(
                    "UPDATE config.api_keys SET expires_at=now() WHERE public_id::text=:id"
                ),
                {"id": first["id"]},
            )
        assert await use(first["key"]) == 401
        report = (
            await c.post(path, json={"name": "report", "scopes": ["usage"]})
        ).json()
        assert await use(report["key"]) == 403
        for url, status in [("usage", 200), ("usage/daily", 200), ("requests", 403)]:
            assert (
                await c.get(
                    "/v1/" + url, headers={"Authorization": "Bearer " + report["key"]}
                )
            ).status_code == status
        old = (await c.post(path, json={"name": "instant"})).json()
        new = (
            await c.post(
                path + "/" + old["id"] + "/rotate", json={"overlap_seconds": 0}
            )
        ).json()
        assert await use(old["key"]) == 401 and await use(new["key"]) == 200
