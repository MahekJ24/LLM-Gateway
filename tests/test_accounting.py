from decimal import Decimal

import pytest


def test_estimate() -> None:
    from llm_gateway.accounting import estimate

    value = estimate(2, 3, Decimal("1.000001"), Decimal(2))
    assert value == Decimal("0.000008000002")
    assert value.as_tuple().exponent == -12
    assert estimate(0, 0, Decimal(0), Decimal(0)) == 0


@pytest.mark.parametrize("missing", range(4))
def test_unknown(missing: int) -> None:
    from llm_gateway.accounting import estimate

    assert (
        estimate(
            None if missing == 0 else 1,
            None if missing == 1 else 1,
            None if missing == 2 else Decimal(1),
            None if missing == 3 else Decimal(1),
        )
        is None
    )


@pytest.mark.parametrize("retry", [False, True], ids=["history", "midflight-repricing"])
async def test_history(
    db_url: str, monkeypatch: pytest.MonkeyPatch, retry: bool
) -> None:
    from uuid import uuid4

    import httpx

    from llm_gateway.accounting import explore, price, summary
    from llm_gateway.config import Settings
    from llm_gateway.main import create_app
    from llm_gateway.registry import provision, register, revoke

    versions: list[int] = []

    async def scripted(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        if retry:
            versions.append(
                await price(factory, model, Decimal(len(versions) + 2), Decimal(3))
            )
            if len(versions) == 1:
                return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "message": {"role": "assistant", "content": "ok"},
                "done": True,
                "prompt_eval_count": 2,
                "eval_count": 1,
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", scripted)
    app = create_app(
        Settings(
            database_url=db_url,
            max_retries=1,
            pool_size=1,
            max_overflow=0,
            pool_timeout=1,
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        factory = app.state.sessions
        alias = "acct" + uuid4().hex
        model = "ollama/" + alias
        await register(factory, "ollama", alias, alias)
        key = await provision(factory, uuid4().hex, [alias, "demo"])
        other = await provision(factory, uuid4().hex, [alias, "demo"])
        prompt = uuid4().hex

        async def send(name: str) -> None:
            response = await client.post(
                "/v1/chat/completions",
                headers={"Authorization": f"Bearer {key}"},
                json={"model": name, "messages": [{"role": "user", "content": prompt}]},
            )
            assert response.status_code == 200

        try:
            first = await price(factory, model, Decimal(1), Decimal(2))
            await send(alias)
            if retry:
                item = (await explore(factory, key))["items"][0]
                attempts = item["attempts"]
                assert [a["pricing_version"] for a in attempts] == [first, versions[0]]
                assert versions[1] > versions[0]
                assert attempts[0]["estimated_usd"] is None
                assert Decimal(attempts[1]["estimated_usd"]) == Decimal("0.000007")
                assert item["estimated_usd"] is None
                totals = await summary(factory, key, period="month")
                assert sum(r["attempts"] for r in totals) == 2
                assert sum(r["failed_attempts"] for r in totals) == 1
                assert sum(r["unknown_costs"] for r in totals) == 1
                assert sum(Decimal(r["known_usd"] or "0") for r in totals) == Decimal(
                    "0.000007"
                )
                assert all(
                    r["estimated_usd"] is None for r in totals if r["unknown_costs"]
                )
                return
            second = await price(factory, model, Decimal(2), Decimal(3))
            assert second > first
            await send(alias)
            await send("demo")
            page = await explore(factory, key, limit=2)
            assert prompt not in str(page)
            assert len(page["items"]) == 2
            assert page["items"][0]["attempts"][0]["estimated_usd"] is None
            latest = page["items"][1]["attempts"][0]
            assert latest["pricing_version"] == second
            assert Decimal(latest["estimated_usd"]) == Decimal("0.000007")
            assert page["next_cursor"]
            tail = await explore(factory, key, limit=2, cursor=page["next_cursor"])
            assert len(tail["items"]) == 1 and tail["next_cursor"] is None
            prior = tail["items"][0]["attempts"][0]
            assert prior["pricing_version"] == first
            assert Decimal(prior["estimated_usd"]) == Decimal("0.000004")
            assert (await explore(factory, other))["items"] == []
            assert await summary(factory, other) == []
            rows = await summary(factory, key)
            assert all(row["bucket"] for row in rows)
            assert sum(row["attempts"] for row in rows if row["model_id"] == model) == 2
            assert sum(
                Decimal(row["estimated_usd"])
                for row in rows
                if row["model_id"] == model
            ) == Decimal("0.000011")
            mock = next(row for row in rows if row["model_id"] == "mock/echo")
            assert mock["unknown_costs"] == 1 and mock["estimated_usd"] is None
            with pytest.raises(ValueError):
                await explore(factory, key, cursor="bad cursor")
        finally:
            await revoke(factory, key)
            await revoke(factory, other)
        with pytest.raises(PermissionError):
            await explore(factory, key)
        with pytest.raises(PermissionError):
            await summary(factory, key)
