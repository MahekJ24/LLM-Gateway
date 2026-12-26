import asyncio
import os
from uuid import uuid4

import pytest
from redis.asyncio import Redis

from llm_gateway.routing import Rejected
from llm_gateway.traffic import Lease, Limits


@pytest.fixture
def redis_url() -> str:
    url = os.getenv("TEST_REDIS_URL")
    if not url:
        pytest.skip("Set TEST_REDIS_URL")
    return url


async def test_workers(redis_url: str) -> None:
    async with Redis.from_url(redis_url) as a, Redis.from_url(redis_url) as b:
        ws = uuid4().hex

        async def spend(i: int) -> int:
            lease = Lease(a if i % 2 else b)
            try:
                await lease.acquire({ws: Limits(rpm=4, tpm=30)}, 10)
                return 200
            except Rejected as exc:
                return exc.status
            finally:
                await lease.release()

        assert (
            sorted(await asyncio.gather(*(spend(i) for i in range(14))))
            == [200] * 3 + [429] * 11
        )


async def test_no_partial_debit(redis_url: str) -> None:
    async with Redis.from_url(redis_url) as client:
        ws, key = uuid4().hex, uuid4().hex
        lease = Lease(client)
        with pytest.raises(Rejected, match="token"):
            await lease.acquire({ws: Limits(rpm=1), key: Limits(tpm=1)}, 2)
        await lease.acquire({ws: Limits(rpm=1)}, 1)
        await lease.release()


async def test_outage() -> None:
    async with Redis.from_url(
        "redis://127.0.0.1:1", socket_connect_timeout=0.1
    ) as failed:
        for client in (None, failed):
            with pytest.raises(Rejected) as exc:
                await Lease(client).acquire({"x": Limits(rpm=1)}, 1)
            assert exc.value.status == 503


async def test_refill_and_retry(redis_url: str) -> None:
    async with Redis.from_url(redis_url) as client:
        key = uuid4().hex
        lease = Lease(client)
        rules = {key: Limits(rpm=1, tpm=600, concurrency=1)}
        await lease.acquire(rules, 600)
        with pytest.raises(Rejected, match="token"):
            await lease.acquire(rules, 1)
        await asyncio.sleep(0.2)
        await lease.acquire(rules, 1)
        await lease.release()
        with pytest.raises(Rejected, match="request"):
            await Lease(client).acquire(rules, 1)


async def test_retry_and_playground(
    db_url: str, redis_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from llm_gateway import providers
    from llm_gateway.config import Settings
    from llm_gateway.main import create_app
    from llm_gateway.management import create_owner

    calls = 0

    async def unavailable(*args: object) -> None:
        nonlocal calls
        calls += 1
        raise providers.ProviderFailure("provider_unavailable", 503)

    monkeypatch.setattr(providers, "generate", unavailable)
    app = create_app(
        Settings.model_validate(
            {"database_url": db_url, "redis_url": redis_url, "max_retries": 1}
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test/manage/"
        ) as c,
    ):
        secret = await create_owner(
            app.state.sessions, uuid4().hex + "@example.com", "team"
        )
        c.headers["Authorization"] = (
            "Bearer " + (await c.post("login", json={"secret": secret})).json()["token"]
        )
        aid = (
            await c.post("apps", json={"name": "lab", "models": ["mock/echo"]})
        ).json()["id"]
        target = f"traffic/application/{aid}"
        assert (await c.put(target, json={"rpm": 0})).status_code == 400
        assert (await c.put(target, json={"tpm": 20})).status_code == 200
        body = {
            "model": "mock/echo",
            "messages": [{"role": "user", "content": "test"}],
            "max_tokens": 8,
        }
        # A second 20-unit attempt cannot fit after the first provider failure.
        assert (await c.post(f"apps/{aid}/play", json=body)).status_code == 429
        assert calls == 1
        assert (await c.put(target, json={})).status_code == 200
        assert (await c.post(f"apps/{aid}/play", json=body)).status_code == 503
        assert calls == 3
