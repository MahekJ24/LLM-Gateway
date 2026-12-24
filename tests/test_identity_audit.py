import asyncio
from uuid import uuid4

from httpx import ASGITransport, AsyncClient

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import digest


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


async def test_enrollment_and_session_isolation(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        email = uuid4().hex + "@example.com"
        secret = await create_owner(app.state.sessions, email, uuid4().hex)
        other = await create_owner(
            app.state.sessions, uuid4().hex + "@example.com", uuid4().hex
        )

        async def login(**credentials: str) -> str:
            response = await client.post("/manage/login", json=credentials)
            assert response.status_code == 200
            return str(response.json()["token"])

        legacy = await login(secret=secret)
        second = await login(secret=secret)
        foreign = await login(secret=other)
        password = uuid4().hex
        form = {"secret": secret, "password": password}
        enrolled = await client.post("/manage/enroll", json=form)
        assert enrolled.status_code == 200
        assert (await client.post("/manage/enroll", json=form)).status_code in (
            401,
            403,
            409,
        )
        assert (
            await client.post("/manage/login", json={"secret": secret})
        ).status_code == 401
        for old in (legacy, second):
            assert (
                await client.get("/manage/me", headers=bearer(old))
            ).status_code == 401
        current = await login(email=email, password=password)
        sibling = await login(email=email, password=password)
        assert current != sibling
        path = "/manage/sessions"
        assert (await client.get(path)).status_code == 401
        listing = await client.get(path, headers=bearer(current))
        assert listing.status_code == 200
        for value in (
            secret,
            password,
            legacy,
            second,
            current,
            sibling,
            foreign,
            other,
        ):
            assert value not in listing.text and digest(value) not in listing.text
        rows = listing.json()
        assert all(r["id"] and r["expires_at"] for r in rows)
        (current_id,) = [r["id"] for r in rows if r["current"]]
        sibling_rows = (await client.get(path, headers=bearer(sibling))).json()
        (sibling_id,) = [r["id"] for r in sibling_rows if r["current"]]
        assert current_id != sibling_id
        foreign_rows = (await client.get(path, headers=bearer(foreign))).json()
        assert not {r["id"] for r in foreign_rows}.intersection(r["id"] for r in rows)
        endpoint = f"{path}/{sibling_id}"
        assert (
            await client.delete(endpoint, headers=bearer(foreign))
        ).status_code == 404
        assert (
            await client.get("/manage/me", headers=bearer(sibling))
        ).status_code == 200
        assert (
            await client.delete(endpoint, headers=bearer(current))
        ).status_code == 200
        assert (await client.get(path, headers=bearer(sibling))).status_code == 401
        assert (await client.get(path, headers=bearer(current))).status_code == 200


async def test_enrollment_is_atomic(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        email = uuid4().hex + "@example.com"
        secret = await create_owner(app.state.sessions, email, uuid4().hex)
        short = uuid4().hex[:14]

        async def enroll(password: str) -> int:
            result = await client.post(
                "/manage/enroll", json={"secret": secret, "password": password}
            )
            for value in (password, secret, digest(secret)):
                assert value not in result.text
            return result.status_code

        assert await enroll(short) == 400
        passwords = [uuid4().hex, uuid4().hex]
        outcomes = await asyncio.gather(*(enroll(p) for p in passwords))
        assert outcomes.count(200) == 1
        for password, status in zip(passwords, outcomes, strict=True):
            assert status in (200, 401, 403, 409)
            response = await client.post(
                "/manage/login", json={"email": email, "password": password}
            )
            assert response.status_code == (200 if status == 200 else 401)
            assert password not in response.text


async def test_legacy_invalid_address_preserves_access(db_url: str) -> None:
    from sqlalchemy import text

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        address = uuid4().hex + "@example.com"
        secret = await create_owner(factory, address, uuid4().hex)
        async with factory.begin() as s:
            await s.execute(
                text("UPDATE config.accounts SET email=:legacy WHERE email=:address"),
                {"legacy": "legacy " + address, "address": address},
            )
        result = await client.post(
            "/manage/enroll", json={"secret": secret, "password": uuid4().hex}
        )
        assert result.status_code == 400
        assert (
            await client.post("/manage/login", json={"secret": secret})
        ).status_code == 200
