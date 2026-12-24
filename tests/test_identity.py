import asyncio
from pathlib import Path
from uuid import uuid4

import httpx
from sqlalchemy import text

from llm_gateway.config import Settings
from llm_gateway.main import create_app


def test_identity_controls() -> None:
    page = Path("src/llm_gateway/index.html").read_text()
    for control in (
        "identityMode",
        "password",
        "loginEmail",
        "sessionList",
        "revokeOthers",
    ):
        assert f'id="{control}"' in page


async def test_invite_and_recovery(db_url: str) -> None:
    from llm_gateway.identity import issue_code, set_enabled

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        factory = app.state.sessions
        email = uuid4().hex + "@example.org"
        code = await issue_code(factory, email, "invite", "Team")
        password = " " + uuid4().hex + " "
        body = {"email": email, "code": code, "password": password}
        assert (await c.post("register", json={**body, "password": "short"})).is_error
        assert (
            await c.post("register", json={**body, "email": "other@example.com"})
        ).is_error
        assert (await c.post("reset", json=body)).is_error
        a, b = await asyncio.gather(
            c.post("register", json=body), c.post("register", json=body)
        )
        assert sum(r.is_success for r in (a, b)) == 1
        assert password not in a.text + b.text and code not in a.text + b.text
        creds = {"email": email.upper(), "password": password}
        assert (
            await c.post("login", json={**creds, "password": password.strip()})
        ).status_code == 401
        session = (await c.post("login", json=creds)).json()["token"]
        c.headers["Authorization"] = "Bearer " + session
        assert (await c.get("me")).json()["workspace"] == "Team"
        async with factory.begin() as s:
            encoded = await s.scalar(
                text("SELECT password_hash FROM config.accounts WHERE email=:e"),
                {"e": email},
            )
            assert encoded.startswith("$argon2id$") and password not in encoded
        reset = await issue_code(factory, email, "reset")
        new = uuid4().hex
        replacement = {"email": email, "code": reset, "password": new}
        assert (await c.post("reset", json=replacement)).is_success
        assert (await c.post("reset", json=replacement)).is_error
        assert (await c.get("me")).status_code == 401
        assert (await c.post("login", json=creds)).status_code == 401
        creds["password"] = new
        session = (await c.post("login", json=creds)).json()["token"]
        c.headers["Authorization"] = "Bearer " + session
        await set_enabled(factory, email, False)
        assert (await c.post("login", json=creds)).status_code == 401
        await set_enabled(factory, email, True)
        assert (await c.get("me")).status_code == 401
        for _ in range(6):
            r = await c.post("login", json={**creds, "password": uuid4().hex})
        assert r.status_code == 429


async def test_expired_invitation(db_url: str) -> None:
    from llm_gateway.identity import issue_code

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        email = uuid4().hex + "@example.org"
        code = await issue_code(app.state.sessions, email, "invite", "Lab")
        async with app.state.sessions.begin() as s:
            await s.execute(
                text(
                    "UPDATE config.identity_codes SET expires_at=now() WHERE email=:e"
                ),
                {"e": email},
            )
        assert (
            await c.post(
                "/manage/register",
                json={"email": email, "code": code, "password": uuid4().hex},
            )
        ).is_error


async def test_change_and_revoke_others(db_url: str) -> None:
    from llm_gateway.identity import issue_code

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        email = uuid4().hex + "@example.org"
        code = await issue_code(app.state.sessions, email, "invite", "Team")
        creds = {"email": email, "password": uuid4().hex}
        assert (await c.post("register", json={**creds, "code": code})).is_success
        first = (await c.post("login", json=creds)).json()["token"]
        second = (await c.post("login", json=creds)).json()["token"]
        c.headers["Authorization"] = "Bearer " + first
        assert (await c.delete("sessions/others")).is_success
        assert (
            await c.get("me", headers={"Authorization": "Bearer " + second})
        ).status_code == 401
        new = uuid4().hex
        assert (
            await c.post("password", json={"current": new, "password": new})
        ).is_error
        assert (
            await c.post(
                "password", json={"current": creds["password"], "password": new}
            )
        ).is_success
        assert (await c.get("me")).status_code == 401
        assert (await c.post("login", json=creds)).status_code == 401
        assert (
            await c.post("login", json={"email": email, "password": new})
        ).is_success
