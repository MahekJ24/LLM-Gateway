import asyncio
from uuid import uuid4

from httpx import ASGITransport, AsyncClient
from sqlalchemy import text

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import digest


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def test_device_lifecycle(db_url: str) -> None:
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):

        async def owner() -> str:
            secret = await create_owner(
                app.state.sessions, uuid4().hex + "@example.com", uuid4().hex
            )
            login = await client.post("/manage/login", json={"secret": secret})
            assert login.status_code == 200
            return str(login.json()["token"])

        first = await owner()
        other = await owner()
        path = "/manage/devices"
        assert (await client.get(path)).status_code == 401
        assert (await client.post(path, json={"name": "anonymous"})).status_code == 401
        issued = await client.post(path, headers=bearer(first), json={"name": "Laptop"})
        assert issued.status_code == 200
        device = issued.json()["id"]
        code = issued.json()["code"]
        assert code and device and code != device
        url = f"{path}/{device}"
        assert (await client.get(path, headers=bearer(other))).json() == []
        assert (await client.delete(url, headers=bearer(other))).status_code == 404
        assert (await client.get("/manage/me", headers=bearer(code))).status_code == 401

        async def pair() -> tuple[int, str]:
            result = await client.post("/manage/pair", json={"code": code})
            assert code not in result.text
            return result.status_code, result.json().get("token", "")

        results = await asyncio.gather(pair(), pair())
        assert sum(status == 200 for status, _ in results) == 1
        (token,) = [value for _, value in results if value]
        assert token not in (code, first, other)
        status, leaked = await pair()
        assert 400 <= status < 500 and not leaked
        listing = await client.get(path, headers=bearer(first))
        assert listing.status_code == 200
        (item,) = listing.json()
        assert item["id"] == device and item["name"] == "Laptop"
        for value in (code, token, first):
            assert value not in listing.text and digest(value) not in listing.text
        assert (
            await client.get("/manage/me", headers=bearer(token))
        ).status_code == 401
        assert (await client.delete(url, headers=bearer(first))).status_code == 200
        assert (
            await client.get("/manage/me", headers=bearer(token))
        ).status_code == 401
        assert (
            await client.get("/manage/me", headers=bearer(first))
        ).status_code == 200
        status, leaked = await pair()
        assert 400 <= status < 500 and not leaked

        unused = await client.post(
            path, headers=bearer(first), json={"name": "Pending"}
        )
        pending = unused.json()
        assert pending["code"] != code
        revoked = await client.delete(f"{path}/{pending['id']}", headers=bearer(first))
        assert revoked.status_code == 200
        refused = await client.post("/manage/pair", json={"code": pending["code"]})
        assert 400 <= refused.status_code < 500 and "token" not in refused.json()

        expired = (
            await client.post(path, headers=bearer(first), json={"name": "Expired"})
        ).json()
        async with app.state.sessions.begin() as s:
            assert await s.scalar(
                text(
                    "UPDATE config.devices SET expires_at=now() WHERE id=:id RETURNING true"
                ),
                {"id": expired["id"]},
            )
        response = await client.post("/manage/pair", json={"code": expired["code"]})
        assert 400 <= response.status_code < 500 and "token" not in response.json()


def test_device_transit_requires_boolean_consent() -> None:
    import pytest
    from pydantic import ValidationError

    from llm_gateway.devices import Approval

    for value in (1, 0, "true", None, False):
        with pytest.raises(ValidationError):
            Approval.model_validate({"name": "local", "allow_cloud_transit": value})
    assert Approval.model_validate(
        {"name": "local", "allow_cloud_transit": True}
    ).allow_cloud_transit
