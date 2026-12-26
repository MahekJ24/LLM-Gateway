import asyncio
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from llm_gateway import accounting, providers, registry
from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.management import create_owner


async def test_parallel_budget_and_settlement(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(Settings(database_url=db_url, pool_size=1, max_overflow=0))
    entered = asyncio.Event()
    release = asyncio.Event()
    calls = 0

    async def generate(*args: object) -> providers.Completion:
        nonlocal calls
        calls += 1
        entered.set()
        await asyncio.wait_for(release.wait(), 10)
        return providers.Completion("ok", 4, 6)

    monkeypatch.setattr(providers, "generate", generate)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        db = app.state.sessions
        alias = "budget" + uuid4().hex
        model = "gemini/" + alias
        await registry.register(db, "gemini", alias, alias)
        await accounting.price(db, model, Decimal(1), Decimal(1))
        secret = await create_owner(
            db, uuid4().hex + "@example.org", "budget", ("mock/echo", model)
        )
        c.headers["Authorization"] = (
            "Bearer "
            + (await c.post("/manage/login", json={"secret": secret})).json()["token"]
        )
        aid = (
            await c.post(
                "/manage/apps",
                json={
                    "name": "sample",
                    "models": [model, "mock/echo"],
                    "policy": "flexible",
                },
            )
        ).json()["id"]
        token = (
            await c.post(f"/manage/apps/{aid}/keys", json={"name": "test"})
        ).json()["key"]
        path = "/manage/budgets/application/" + aid

        async def chat(mid: str = model) -> httpx.Response:
            return await c.post(
                "/v1/chat/completions",
                json={
                    "model": mid,
                    "messages": [{"role": "user", "content": "test"}],
                    "max_tokens": 8,
                },
                headers={"Authorization": "Bearer " + token},
            )

        policy = {"mode": "hybrid", "limit_usd": "0.000020", "thresholds": [50, 90]}
        assert (await c.put(path, json=policy)).status_code == 200
        first = asyncio.create_task(chat())
        await asyncio.wait_for(entered.wait(), 5)
        try:
            # One connection is sufficient while the first provider is busy.
            assert (await chat()).status_code == 429
            assert Decimal((await c.get(path)).json()["reserved_usd"]) == Decimal(
                "0.000020"
            )
            await accounting.price(db, model, Decimal(2), Decimal(2))
        finally:
            release.set()
        assert (await first).status_code == 200 and calls == 1
        usage = (await c.get(f"/manage/apps/{aid}/overview")).json()["keys"][0]
        assert usage["requests_used"] == 1
        summary = (await c.get(path)).json()
        assert Decimal(summary["reserved_usd"]) == 0 and Decimal(
            summary["spent_usd"]
        ) == Decimal("0.000010")
        assert summary["alerts"] == [50]
        assert (await chat()).status_code == 429
        assert (await chat("mock/echo")).status_code == 200
        assert (await c.put(path, json={**policy, "mode": "soft"})).status_code == 200
        assert (await chat()).status_code == 200
        from llm_gateway import budgets

        async with db.begin() as s:
            rid = await s.scalar(
                text(
                    "SELECT id FROM operational.budget_reservations WHERE application_id=:a ORDER BY created_at DESC LIMIT 1"
                ),
                {"a": aid},
            )
            assert not await budgets.settle(s, rid, Decimal(1))
        summary = (await c.get(path)).json()
        assert Decimal(summary["spent_usd"]) == Decimal("0.000030") and summary[
            "alerts"
        ] == [50, 90]

        async def timeout(*args: object) -> None:
            raise TimeoutError

        monkeypatch.setattr(providers, "generate", timeout)
        assert (await chat()).status_code == 504
        summary = (await c.get(path)).json()
        assert Decimal(summary["reserved_usd"]) == Decimal("0.000040")
        reconcile = "/manage/budgets/reconcile/" + summary["pending"][0]["id"]
        assert (
            await c.post(reconcile, json={"actual_usd": "0.000003"})
        ).status_code == 200
        assert (
            await c.post(reconcile, json={"actual_usd": "0.000003"})
        ).status_code == 409
        summary = (await c.get(path)).json()
        assert (
            Decimal(summary["spent_usd"]) == Decimal("0.000033")
            and not summary["pending"]
        )


async def test_billable_reasoning_tokens() -> None:
    from llm_gateway.contracts import ChatRequest

    def send(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": "ok"}]}}
                ],
                "usageMetadata": {
                    "promptTokenCount": 4,
                    "candidatesTokenCount": 2,
                    "thoughtsTokenCount": 5,
                },
            },
        )

    req = ChatRequest.model_validate(
        {"model": "example", "messages": [{"role": "user", "content": "test"}]}
    )
    settings = Settings.model_validate(
        {
            "database_url": "postgresql+asyncpg://localhost/test",
            "gemini_api_key": uuid4().hex,
        }
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(send)) as c:
        out = await providers.generate("gemini", "example", req, c, settings)
    assert out.output_tokens == 7


async def test_multi_key_contention_and_crash_recovery(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = create_app(Settings(database_url=db_url, pool_size=6))
    calls = 0

    async def crash(*args: object) -> None:
        nonlocal calls
        calls += 1
        raise RuntimeError("simulated interruption after dispatch")

    monkeypatch.setattr(providers, "generate", crash)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as c,
    ):
        db = app.state.sessions
        alias = "race" + uuid4().hex
        model = "gemini/" + alias
        await registry.register(db, "gemini", alias, alias)
        await accounting.price(db, model, Decimal(1), Decimal(1))
        secret = await create_owner(
            db, uuid4().hex + "@example.org", "budget", (model,)
        )
        c.headers["Authorization"] = (
            "Bearer "
            + (await c.post("/manage/login", json={"secret": secret})).json()["token"]
        )
        ws = (await c.get("/manage/me")).json()["workspace_id"]
        path = "/manage/budgets/workspace/" + ws
        assert (
            await c.put(path, json={"mode": "hard", "limit_usd": "0.000020"})
        ).status_code == 200
        keys = []
        for i in range(6):
            aid = (
                await c.post(
                    "/manage/apps",
                    json={"name": str(i), "models": [model], "policy": "flexible"},
                )
            ).json()["id"]
            keys.append(
                (
                    await c.post(f"/manage/apps/{aid}/keys", json={"name": "test"})
                ).json()["key"]
            )

        async def send(key: str) -> int:
            return (
                await c.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer " + key},
                    json={
                        "model": model,
                        "messages": [{"role": "user", "content": "test"}],
                        "max_tokens": 8,
                    },
                )
            ).status_code

        assert sorted(await asyncio.gather(*(send(k) for k in keys))) == [429] * 5 + [
            500
        ]
        assert calls == 1
        summary = (await c.get(path)).json()
        assert (
            Decimal(summary["reserved_usd"]) == Decimal("0.000020")
            and not summary["pending"]
        )
        async with db.begin() as s:
            rid = await s.scalar(
                text(
                    "SELECT id FROM operational.budget_reservations WHERE workspace_id=:ws"
                ),
                {"ws": ws},
            )

        async def reconcile() -> int:
            return (
                await c.post(
                    "/manage/budgets/reconcile/" + rid, json={"actual_usd": "0.000001"}
                )
            ).status_code

        assert await reconcile() == 409
        async with db.begin() as s:
            await s.execute(
                text(
                    "UPDATE operational.budget_reservations SET created_at=now()-interval '7 minutes' WHERE id=:rid"
                ),
                {"rid": rid},
            )
        assert (await c.get(path)).json()["pending"][0]["id"] == rid
        assert sorted(await asyncio.gather(reconcile(), reconcile())) == [200, 409]
        summary = (await c.get(path)).json()
        assert (
            Decimal(summary["spent_usd"]) == Decimal("0.000001")
            and Decimal(summary["reserved_usd"]) == 0
        )
