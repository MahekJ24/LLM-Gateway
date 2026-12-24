import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


def test_ui() -> None:
    html = Path("src/llm_gateway/index.html").read_text()
    assert 'id="workspaceSelect"' in html and 'id="inviteMember"' in html


async def test_switch_limits(db_url: str) -> None:
    app = create_app(
        Settings(database_url=db_url, max_owned_workspaces=2, max_workspace_apps=1)
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        secret = await create_owner(
            app.state.sessions, uuid4().hex + "@example.com", "first"
        )
        for _ in range(2):
            c.headers["Authorization"] = (
                "Bearer "
                + (await c.post("login", json={"secret": secret})).json()["token"]
            )
            assert (await c.get("me")).status_code == 200
        initial = (await c.get("me")).json()["workspace_id"]

        async def create() -> httpx.Response:
            return await c.post(
                "workspaces", json={"name": uuid4().hex, "template": "privacy"}
            )

        results = await asyncio.gather(create(), create())
        assert sorted(r.status_code for r in results) == [200, 409]
        wid = next(r for r in results if r.is_success).json()["id"]
        assert (await c.post(f"workspaces/{wid}/switch")).is_success
        assert (await c.get("me")).json()["template"] == "privacy"
        assert (
            await c.get("apps", headers={"X-Workspace-ID": initial})
        ).status_code == 409

        async def add() -> httpx.Response:
            return await c.post(
                "apps", json={"name": uuid4().hex, "models": ["mock/echo"]}
            )

        assert sorted(r.status_code for r in await asyncio.gather(add(), add())) == [
            200,
            409,
        ]
        assert (await c.post(f"workspaces/{initial}/switch")).is_success
        assert (await c.get("apps")).json() == []
        assert (await c.post("login", json={"secret": secret})).is_success


async def test_pool_rls(db_url: str) -> None:
    from llm_gateway.tenancy import scope

    app = create_app(Settings(database_url=db_url, pool_size=1, max_overflow=0))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        factory = app.state.sessions
        ids = []
        for _ in range(2):
            secret = await create_owner(factory, uuid4().hex + "@example.com", "lab")
            c.headers["Authorization"] = (
                "Bearer "
                + (await c.post("login", json={"secret": secret})).json()["token"]
            )
            ids.append((await c.get("me")).json()["workspace_id"])
            assert (
                await c.post("apps", json={"name": "here", "models": ["mock/echo"]})
            ).is_success
        for wid in ids:
            async with factory.begin() as s:
                await scope(s, wid)
                assert list(
                    await s.scalars(
                        text("SELECT workspace_id FROM config.applications")
                    )
                ) == [wid]
            async with factory.begin() as s:
                assert await s.scalar(
                    text(
                        "SELECT current_user=session_user AND nullif(current_setting('gateway.workspace',true),'') IS NULL"
                    )
                )
        with pytest.raises(DBAPIError):
            async with factory.begin() as s:
                await scope(s, ids[0])
                await s.execute(
                    text("UPDATE config.applications SET workspace_id=:ws"),
                    {"ws": ids[1]},
                )


async def test_developer_demotion(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):

        async def account(email: str) -> dict[str, str]:
            secret = await create_owner(app.state.sessions, email, "lab")
            token = (await c.post("/manage/login", json={"secret": secret})).json()[
                "token"
            ]
            return {"Authorization": "Bearer " + token}

        email = uuid4().hex + "@example.net"
        admin = await account(uuid4().hex + "@example.net")
        dev = await account(email)
        wid = (await c.get("/manage/me", headers=admin)).json()["workspace_id"]
        ticket = (
            await c.post(
                "/manage/invitations",
                headers=admin,
                json={"role": "developer", "email": email},
            )
        ).json()
        assert (
            await c.post(
                "/manage/invitations/accept", headers=dev, json={"code": ticket["code"]}
            )
        ).is_success
        assert (
            await c.post(f"/manage/workspaces/{wid}/switch", headers=dev)
        ).is_success
        uid = (await c.get("/manage/me", headers=dev)).json()["account_id"]
        path = "/manage/members/" + uid
        assert (
            await c.put(path, headers=dev, json={"role": "admin"})
        ).status_code == 403
        aid = (
            await c.post(
                "/manage/apps",
                headers=dev,
                json={"name": "demo", "models": ["mock/echo"]},
            )
        ).json()["id"]
        key = (
            await c.post(f"/manage/apps/{aid}/keys", headers=dev, json={"name": "demo"})
        ).json()["key"]

        async def call() -> int:
            return (
                await c.post(
                    "/v1/chat/completions",
                    json={
                        "model": "mock/echo",
                        "messages": [{"role": "user", "content": "hello"}],
                    },
                    headers={"Authorization": "Bearer " + key},
                )
            ).status_code

        assert await call() == 200
        assert (await c.put(path, headers=admin, json={"role": "viewer"})).is_success
        assert await call() == 401
        assert (await c.get("/manage/me", headers=dev)).json()["role"] == "viewer"
        assert (await c.delete(path, headers=admin)).is_success
        assert (await c.get("/manage/me", headers=dev)).status_code == 401
