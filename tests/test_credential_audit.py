import base64
import logging
import secrets
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport, Request, Response

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


async def test_credential_scope(
    db_url: str, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def offline(self: AsyncHTTPTransport, request: Request) -> Response:
        pytest.fail("Credential management must not call external services")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", offline)
    caplog.set_level(logging.INFO)
    master = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    env, workspace, marker = [secrets.token_urlsafe(32) for _ in range(3)]

    def redacted(text: str) -> None:
        if any(v in text for v in (master, env, workspace, marker)):
            pytest.fail("Credential content leaked")

    async def inspect(response: Response) -> None:
        await response.aread()
        redacted(response.text)

    app = create_app(
        Settings.model_validate(
            {
                "database_url": db_url,
                "gemini_api_key": env,
                "credential_master_key": master,
            }
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            event_hooks={"response": [inspect]},
        ) as client,
    ):

        async def account() -> tuple[str, dict[str, str]]:
            email = uuid4().hex + "@example.com"
            secret = await create_owner(app.state.sessions, email, uuid4().hex)
            result = await client.post("/manage/login", json={"secret": secret})
            assert result.status_code == 200
            return email, {"Authorization": "Bearer " + result.json()["token"]}

        _, owner = await account()
        email, member = await account()
        _, foreign = await account()
        path = "/manage/credentials/gemini"
        assert (await client.get(path)).status_code == 401
        client.headers.update(owner)
        assert (await client.get(path)).json()["source"] == "environment"
        assert (await client.put(path, json={"key": workspace})).status_code == 200
        assert (await client.get(path)).json()["source"] == "workspace"
        assert (await client.get(path, headers=foreign)).json()[
            "source"
        ] == "environment"
        assert (await client.delete(path, headers=foreign)).status_code == 200
        assert (await client.get(path, headers=foreign)).json()["source"] == "disabled"
        for bad in (
            {"key": [marker]},
            {"key": marker, "unexpected": True},
            {"key": "  "},
        ):
            assert (await client.put(path, json=bad)).status_code == 400
        assert (await client.get(path)).json()["source"] == "workspace"
        ws = (await client.get("/manage/me")).json()["workspace_id"]
        invite = await client.post(
            "/manage/invitations", json={"email": email, "role": "developer"}
        )
        assert (
            await client.post(
                "/manage/invitations/accept",
                headers=member,
                json={"code": invite.json()["code"]},
            )
        ).status_code == 200
        assert (
            await client.post(f"/manage/workspaces/{ws}/switch", headers=member)
        ).status_code == 200
        assert (await client.get(path, headers=member)).status_code == 403
        assert (
            await client.put(path, headers=member, json={"key": marker})
        ).status_code == 403
        assert (await client.delete(path, headers=member)).status_code == 403
        rows = (await client.get("/manage/members")).json()["members"]
        uid = next(row["id"] for row in rows if row["email"] == email)
        assert (
            await client.put(f"/manage/members/{uid}", json={"role": "admin"})
        ).status_code == 200
        assert (await client.get(path, headers=member)).json()["source"] == "workspace"
        assert (await client.delete(path, headers=member)).status_code == 200
        assert (await client.get(path)).json()["source"] == "disabled"
        assert (
            await client.put(path, headers=member, json={"key": marker})
        ).status_code == 200
        assert (await client.get(path)).json()["source"] == "workspace"
        assert (await client.get(path, headers=foreign)).json()["source"] == "disabled"
    redacted(caplog.text)
