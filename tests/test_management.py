from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient

from llm_gateway.config import Settings
from llm_gateway.main import create_app


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_workspace_isolation(db_url: str) -> None:
    from llm_gateway.management import create_owner

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):

        async def owner() -> str:
            secret = await create_owner(
                app.state.sessions, uuid4().hex + "@example.com", uuid4().hex
            )
            res = await client.post("/manage/login", json={"secret": secret})
            assert res.status_code == 200
            token = str(res.json()["token"])
            assert token and token != secret
            return token

        first = await owner()
        second = await owner()
        assert first != second
        assert (
            await client.get("/manage/apps", headers=bearer(uuid4().hex))
        ).status_code == 401
        assert (await client.post("/manage/signup", json={})).status_code == 404
        client.headers.update(bearer(first))
        created = await client.post(
            "/manage/apps",
            json={"name": uuid4().hex, "models": ["mock/echo"], "automatic": True},
        )
        assert created.status_code == 200
        duplicate = await client.post(
            "/manage/apps",
            content=created.request.content,
            headers={"Content-Type": "application/json"},
        )
        assert duplicate.status_code == 409
        aid = created.json()["id"]
        path = f"/manage/apps/{aid}/keys"
        assert (await client.get("/manage/apps", headers=bearer(second))).json() == []
        assert (
            await client.post(path, headers=bearer(second), json={"name": "foreign"})
        ).status_code == 404
        keys = []
        for name in ("first", "second"):
            result = await client.post(path, json={"name": name})
            assert result.status_code == 200
            keys.append(result.json())
        assert keys[0]["key"] != keys[1]["key"]
        listed = await client.get("/manage/apps")
        assert [a["id"] for a in listed.json()] == [aid]
        assert all(k["key"] not in listed.text for k in keys)
        url = path + "/" + str(keys[0]["id"])
        assert (await client.delete(url, headers=bearer(second))).status_code == 404

        async def chat(token: str) -> int:
            return (
                await client.post(
                    "/v1/chat/completions",
                    headers=bearer(token),
                    json={
                        "model": "auto",
                        "messages": [{"role": "user", "content": "ping"}],
                    },
                )
            ).status_code

        assert await chat(first) == 401
        for k in keys:
            assert (
                await client.get("/manage/apps", headers=bearer(k["key"]))
            ).status_code == 401
            assert await chat(k["key"]) == 200
        assert (await client.delete(url)).status_code == 200
        assert await chat(keys[0]["key"]) == 401
        assert await chat(keys[1]["key"]) == 200
        assert (await client.post("/manage/logout")).status_code == 200
        assert (await client.get("/manage/apps")).status_code == 401


async def test_unauthenticated_management(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        invalid = uuid4().hex
        response = await client.post("/manage/login", json={"secret": invalid})
        assert response.status_code == 401
        assert invalid not in response.text
        assert (await client.get("/manage/apps")).status_code == 401
        assert (
            await client.post(
                "/manage/apps",
                json={
                    "name": "unauthenticated",
                    "models": ["mock/echo"],
                    "automatic": True,
                },
            )
        ).status_code == 401


async def test_owner_policy_and_activity(db_url: str) -> None:

    from sqlalchemy import text

    from llm_gateway.management import create_owner
    from llm_gateway.registry import digest, register

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        alias = "restricted" + uuid4().hex
        await register(factory, "ollama", alias, alias)

        async def login() -> str:
            secret = await create_owner(
                factory, uuid4().hex + "@example.com", uuid4().hex
            )
            response = await client.post("/manage/login", json={"secret": secret})
            assert response.status_code == 200
            return str(response.json()["token"])

        token = await login()
        foreign = await login()
        client.headers.update(bearer(token))
        me = await client.get("/manage/me")
        assert me.status_code == 200
        models = me.json()["models"]
        assert isinstance(models, list) and "mock/echo" in models
        assert "ollama/" + alias not in models
        body = {"name": uuid4().hex, "models": ["mock/echo"], "automatic": True}
        forbidden = {**body, "models": ["mock/echo", "ollama/" + alias]}
        assert (await client.post("/manage/apps", json=forbidden)).status_code == 403
        created = await client.post("/manage/apps", json=body)
        assert created.status_code == 200
        path = "/manage/apps/" + created.json()["id"]
        assert (await client.put(path, json=forbidden)).status_code == 403
        assert (
            await client.put(path, json=body, headers=bearer(foreign))
        ).status_code == 404
        assert (
            await client.get(path + "/overview", headers=bearer(foreign))
        ).status_code == 404
        issued = await client.post(path + "/keys", json={"name": "primary"})
        key = issued.json()["key"]
        prompt = uuid4().hex

        async def chat(model: str) -> int:
            result = await client.post(
                "/v1/chat/completions",
                headers=bearer(key),
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": prompt}],
                },
            )
            return result.status_code

        assert await chat("auto") == 200
        history = await client.get(path + "/overview")
        assert history.status_code == 200
        for field in ("requests", "usage", "keys"):
            values = history.json()[field]
            assert isinstance(values, list) and len(values) == 1
        for private in (
            prompt,
            key,
            digest(key),
            "key_hash",
            token,
        ):
            assert private not in history.text
        assert (
            await client.put(path, json={**body, "automatic": False})
        ).status_code == 200
        assert await chat("auto") == 400
        assert await chat("mock/echo") == 200
        async with factory.begin() as s:
            changed = await s.scalar(
                text(
                    "UPDATE config.sessions SET expires_at=now()-interval '1 second' WHERE token_hash=:digest RETURNING true"
                ),
                {"digest": digest(token)},
            )
            assert changed
        assert (await client.get("/manage/me")).status_code == 401
        assert (await client.get(path + "/overview")).status_code == 401
        assert (
            await client.get("/manage/me", headers=bearer(foreign))
        ).status_code == 200


async def test_management_boundaries(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from httpx import AsyncHTTPTransport, Request, Response
    from sqlalchemy import text

    from llm_gateway.management import create_owner
    from llm_gateway.registry import digest, register

    async def offline(self: AsyncHTTPTransport, request: Request) -> Response:
        pytest.fail("Unexpected provider request")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", offline)
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        alias = "owner" + uuid4().hex
        await register(factory, "ollama", alias, alias)
        model = "ollama/" + alias
        body = {"name": uuid4().hex, "models": ["mock/echo"]}
        paths = []
        for _ in range(2):
            secret = await create_owner(
                factory, uuid4().hex + "@example.com", uuid4().hex, ("mock/echo", model)
            )
            login = await client.post("/manage/login", json={"secret": secret})
            assert list(login.json()) == ["token"]
            token = login.json()["token"]
            client.headers.update(bearer(token))
            res = await client.post("/manage/apps", json=body)
            assert res.status_code == 200
            paths.append("/manage/apps/" + res.json()["id"])
        assert paths[0] != paths[1]
        path = paths[1]
        for attrs in (
            {"policy": "provider_restricted"},
            {"policy": "invalid"},
            {"providers": ["gemini"]},
            {"models": ["mock/echo", "mock/echo"]},
        ):
            assert (await client.put(path, json={**body, **attrs})).status_code == 400
        ambiguous = await client.put(
            path,
            headers={"content-type": "application/json"},
            content='{"name":"oops","models":["mock/echo"],"policy":"local_only","policy":"flexible"}',
        )
        assert ambiguous.status_code == 400
        messages = [{"role": "user", "content": "ping"}]
        assert (
            await client.post(
                path + "/play", json={"model": "unavailable", "messages": messages}
            )
        ).status_code == 403
        async with factory.begin() as s:
            assert (
                await s.scalar(
                    text(
                        "SELECT count(*) FROM config.api_keys WHERE application_id=:app AND temporary"
                    ),
                    {"app": path.split("/")[-1]},
                )
                == 0
            )
        key = (await client.post(path + "/keys", json={"name": "active"})).json()["key"]
        for endpoint in ("/manage/me", "/manage/apps", path + "/overview"):
            res = await client.get(endpoint)
            assert res.status_code == 200
            for private in (
                secret,
                token,
                key,
                digest(secret),
                digest(token),
                digest(key),
            ):
                assert private not in res.text

        async def mock_chat() -> int:
            return (
                await client.post(
                    "/v1/chat/completions",
                    headers=bearer(key),
                    json={"model": "mock/echo", "messages": messages},
                )
            ).status_code

        assert await mock_chat() == 200
        assert (
            await client.put(path, json={**body, "models": [model]})
        ).status_code == 200
        assert await mock_chat() == 403
        assert (await client.put(path, json=body)).status_code == 200
        assert await mock_chat() == 200
        async with factory.begin() as s:
            await s.execute(
                text("""DELETE FROM config.workspace_models WHERE model_id='mock/echo'
            AND workspace_id=(SELECT workspace_id FROM config.sessions WHERE token_hash=:h)"""),
                {"h": digest(token)},
            )
        assert await mock_chat() == 403
        assert (
            await client.post(
                path + "/play", json={"model": "mock/echo", "messages": messages}
            )
        ).status_code == 403


async def test_membership_downgrade(db_url: str) -> None:
    from sqlalchemy import text

    from llm_gateway.management import create_owner
    from llm_gateway.registry import digest

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        secret = await create_owner(factory, uuid4().hex + "@example.com", uuid4().hex)
        login = await client.post("/manage/login", json={"secret": secret})
        token = login.json()["token"]
        client.headers.update(bearer(token))
        assert (await client.get("/manage/me")).status_code == 200
        async with factory.begin() as s:
            await s.execute(
                text("""UPDATE config.memberships m SET role='member' FROM config.sessions t
            WHERE m.workspace_id=t.workspace_id AND m.account_id=t.account_id AND t.token_hash=:h"""),
                {"h": digest(token)},
            )
        assert (await client.get("/manage/me")).status_code == 401
        assert (
            await client.post("/manage/login", json={"secret": secret})
        ).status_code == 401
