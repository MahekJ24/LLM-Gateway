import base64
import os
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import provision, register


async def test_dispatch_rotation(db_url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    async def send(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        calls.append(request.headers["x-goog-api-key"])
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": "ok"}]}}
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    env = uuid4().hex
    app = create_app(
        Settings.model_validate(
            {
                "database_url": db_url,
                "gemini_api_key": env,
                "credential_master_key": base64.urlsafe_b64encode(
                    os.urandom(32)
                ).decode(),
            }
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        factory = app.state.sessions
        secret = await create_owner(factory, uuid4().hex + "@example.com", "personal")
        c.headers["Authorization"] = (
            "Bearer "
            + (await c.post("/manage/login", json={"secret": secret})).json()["token"]
        )
        ws = (await c.get("/manage/me")).json()["workspace_id"]
        alias = "alias" + uuid4().hex
        await register(factory, "gemini", alias, alias)
        name = uuid4().hex
        token = await provision(factory, name, [alias], policy="flexible")
        async with factory.begin() as s:
            await s.execute(
                text(
                    "INSERT INTO config.workspace_models SELECT :ws,id FROM config.models WHERE alias=:a"
                ),
                {"ws": ws, "a": alias},
            )
            await s.execute(
                text("UPDATE config.applications SET workspace_id=:ws WHERE name=:n"),
                {"ws": ws, "n": name},
            )

            await s.execute(
                text(
                    "INSERT INTO config.app_models SELECT a.id,m.id,0 FROM config.applications a CROSS JOIN config.models m WHERE a.name=:n AND m.alias=:alias"
                ),
                {"n": name, "alias": alias},
            )

        async def chat() -> int:
            return (
                await c.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer " + token},
                    json={
                        "model": alias,
                        "messages": [{"role": "user", "content": "test"}],
                    },
                )
            ).status_code

        path = "/manage/credentials/gemini"
        assert await chat() == 200
        expected = [env]
        app.state.circuits["gemini"].failure(10**12, 60)
        for _ in range(2):
            key = uuid4().hex
            r = await c.put(path, json={"key": key})
            assert r.status_code == 200 and key not in r.text
            async with factory.begin() as s:
                blob = await s.scalar(
                    text(
                        "SELECT ciphertext FROM config.provider_credentials WHERE workspace_id=:ws"
                    ),
                    {"ws": ws},
                )
                assert key.encode() not in blob
            assert await chat() == 200
            expected.append(key)
            assert calls == expected
        async with factory.begin() as s:
            await s.execute(
                text(
                    "UPDATE config.provider_credentials SET ciphertext='bad' WHERE workspace_id=:ws"
                ),
                {"ws": ws},
            )
        assert await chat() == 503
        assert (await c.delete(path)).status_code == 200
        assert await chat() == 503
        assert calls == expected


async def test_storage_opt_in_and_binding(db_url: str) -> None:
    from cryptography.exceptions import InvalidTag
    from pydantic import SecretStr, ValidationError

    from llm_gateway.credentials import binding, cipher

    with pytest.raises(ValidationError):
        Settings(database_url=db_url, credential_master_key=SecretStr("bad"))
    master = SecretStr(base64.urlsafe_b64encode(os.urandom(32)).decode())
    nonce = os.urandom(12)
    blob = cipher(master).encrypt(nonce, os.urandom(32), binding("one"))
    with pytest.raises(InvalidTag):
        cipher(master).decrypt(nonce, blob, binding("two"))
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        secret = await create_owner(
            app.state.sessions, uuid4().hex + "@example.com", "personal"
        )
        c.headers["Authorization"] = (
            "Bearer " + (await c.post("login", json={"secret": secret})).json()["token"]
        )
        path = "credentials/gemini"
        assert not (await c.get(path)).json()["storage_enabled"]
        assert (await c.put(path, json={"key": uuid4().hex})).status_code == 503
        assert (await c.get(path)).json()["version"] == 0
