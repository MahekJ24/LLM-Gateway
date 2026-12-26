from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, Response

from llm_gateway import providers
from llm_gateway.accounting import price
from llm_gateway.config import Settings
from llm_gateway.contracts import ChatRequest
from llm_gateway.main import create_app
from llm_gateway.management import create_owner
from llm_gateway.registry import register


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": "Bearer " + token}


@pytest.mark.parametrize("level", ["workspace", "application", "key"])
async def test_budget_boundaries(
    db_url: str, monkeypatch: pytest.MonkeyPatch, level: str
) -> None:
    app = create_app(
        Settings.model_validate({"database_url": db_url, "max_retries": 1})
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        names = ["budget" + uuid4().hex for _ in range(2)]
        for alias in names:
            await register(factory, "gemini", alias, alias)
        models = ["gemini/" + alias for alias in names]

        async def account() -> dict[str, str]:
            secret = await create_owner(
                factory, uuid4().hex + "@example.com", uuid4().hex, tuple(models)
            )
            login = await client.post("/manage/login", json={"secret": secret})
            return bearer(login.json()["token"])

        auth, foreign = await account(), await account()
        client.headers.update(auth)
        ws = (await client.get("/manage/me")).json()["workspace_id"]
        created = await client.post(
            "/manage/apps",
            json={
                "name": uuid4().hex,
                "models": models,
                "automatic": True,
                "policy": "flexible",
            },
        )
        aid = created.json()["id"]
        keys = f"/manage/apps/{aid}/keys"
        issued = (await client.post(keys, json={"name": "audit"})).json()
        key, kid = issued["key"], issued["id"]
        target = {"workspace": ws, "application": aid, "key": kid}[level]
        path = f"/manage/budgets/{level}/{target}"
        policy = {"mode": "hard", "limit_usd": "1.00", "thresholds": [50, 80, 90, 100]}
        assert (await client.put(path, json=policy)).status_code == 200
        assert (await client.get(path, headers=foreign)).status_code in (403, 404)
        assert (await client.put(path, headers=foreign, json=policy)).status_code in (
            403,
            404,
        )
        assert (
            await client.put(path, headers=bearer(key), json=policy)
        ).status_code == 401

        async def amounts() -> tuple[Decimal, Decimal]:
            row = (await client.get(path)).json()
            assert isinstance(row["spent_usd"], str) and isinstance(
                row["reserved_usd"], str
            )
            return Decimal(row["spent_usd"]), Decimal(row["reserved_usd"])

        calls: list[str] = []

        async def simulated(
            provider: str,
            model: str,
            request: ChatRequest,
            client: AsyncClient,
            settings: Settings,
        ) -> providers.Completion:
            assert provider == "gemini"
            spent, reserved = await amounts()
            assert spent == 0
            assert reserved == Decimal("0.000044") * (len(calls) + 1)
            calls.append(model)
            if model == names[0]:
                raise providers.ProviderFailure("provider_unavailable", 503)
            return providers.Completion("ok", 2, 1)

        monkeypatch.setattr(providers, "generate", simulated)

        async def chat(token: str, bounded: bool = True) -> Response:
            return await client.post(
                "/v1/chat/completions",
                headers=bearer(token),
                json={
                    "model": "auto",
                    "messages": [{"role": "user", "content": "ping"}],
                    **({"max_tokens": 16} if bounded else {}),
                },
            )

        assert (await chat(key)).status_code == 429
        for mid in models:
            await price(factory, mid, Decimal(1), Decimal(2))
        assert (await chat(key, False)).status_code == 429
        assert not calls
        assert await amounts() == (Decimal(0), Decimal(0))
        replacement = await client.post(
            f"{keys}/{kid}/rotate", json={"overlap_seconds": 60}
        )
        successor = replacement.json()["key"]
        assert (await chat(successor)).status_code == 200
        assert calls == [names[0], names[0], names[1]]
        spent, reserved = await amounts()
        assert spent == Decimal("0.000004")
        assert reserved == Decimal("0.000088")
        assert len((await client.get(path)).json()["pending"]) == 2
        pending = (await client.get(path)).json()["pending"]
        route = "/manage/budgets/reconcile/" + pending[0]["id"]
        charge = {"actual_usd": "0.000003"}
        assert (await client.post(route, headers=foreign, json=charge)).status_code in (
            403,
            404,
            409,
        )
        assert await amounts() == (spent, reserved)
        assert (await client.post(route, json=charge)).status_code == 200
        assert (await client.post(route, json=charge)).status_code == 409
        assert await amounts() == (Decimal("0.000007"), Decimal("0.000044"))
        if level == "workspace":
            lower = [f"/manage/budgets/application/{aid}", f"/manage/budgets/key/{kid}"]
            for child in lower:
                assert (await client.put(child, json=policy)).status_code == 200
            assert (
                await client.put(path, json={**policy, "limit_usd": "0.000090"})
            ).status_code == 200
            assert (await chat(successor)).status_code == 429
            assert len(calls) == 3
            assert await amounts() == (Decimal("0.000007"), Decimal("0.000044"))
            for child in lower:
                row = (await client.get(child)).json()
                assert Decimal(row["reserved_usd"]) == Decimal(row["spent_usd"]) == 0
                assert not row["pending"]
