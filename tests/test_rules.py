from uuid import uuid4

import pytest

from llm_gateway import db, registry
from llm_gateway.config import Settings


async def test_rule_storage(db_url: str) -> None:
    engine = db.create_engine(Settings(database_url=db_url))
    factory = db.session_factory(engine)
    alias = "rule" + uuid4().hex
    try:
        await registry.register(
            factory, "ollama", alias, alias, tasks=("code",), cost_micros=9
        )
        key = await registry.provision(
            factory, alias, [alias], automatic=True, max_cost_micros=8
        )
        async with factory.begin() as session:
            grant = await registry.authenticate(session, key)
            assert grant and grant.max_cost_micros == 8
            model = await registry.resolve(session, key, alias)
            assert model and model.tasks == ("code",) and model.cost_micros == 9
            assert await registry.ordered(session, key) == [model]
        await registry.revoke(factory, key)
    finally:
        await engine.dispose()


async def test_retry_guidance_propagates() -> None:
    import httpx
    import pytest

    from llm_gateway.providers import ProviderFailure, post

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(429, headers={"Retry-After": "8"})
        )
    ) as client:
        with pytest.raises(ProviderFailure) as exc:
            await post(client, "https://example.invalid", {})
        assert exc.value.guidance == 8


async def test_circuit_skips_failed_provider_only_with_authorization(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx

    from llm_gateway.main import create_app
    from llm_gateway.providers import ADAPTERS, Completion, ProviderFailure

    calls: list[int] = []

    async def fail(*args: object, **kwargs: object) -> Completion:
        calls.append(1)
        raise ProviderFailure("provider_unavailable", 503)

    monkeypatch.setitem(ADAPTERS, "ollama", fail)
    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        factory = app.state.sessions
        alias = "breaker" + uuid4().hex
        await registry.register(factory, "ollama", alias, alias)
        key = await registry.provision(
            factory, alias, [alias, "demo"], automatic=True, cross_provider=True
        )
        try:
            for i in range(5):
                r = await client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer " + key},
                    json={
                        "model": alias if i < 4 else "auto",
                        "messages": [{"role": "user", "content": "sample"}],
                    },
                )
                if i == 3:
                    assert r.json()["error"]["code"] == "circuit_open"
                if i == 4:
                    assert r.json()["model"] == "mock/echo"
            assert len(calls) == 3
        finally:
            await registry.revoke(factory, key)
