"""Scripted provider faults through the real ASGI and accounting paths."""

import asyncio
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from llm_gateway.config import Settings
from llm_gateway.main import create_app
from llm_gateway.registry import provision, register, revoke


@pytest.fixture
def script(monkeypatch: pytest.MonkeyPatch) -> list[int | str]:
    events: list[int | str] = []

    async def respond(
        self: httpx.AsyncHTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        assert request.url.path == "/api/chat"
        event = events.pop(0)
        if event == "slow":
            await asyncio.sleep(3)
            raise AssertionError("Timeout did not cancel provider")
        if event == "quota":
            return httpx.Response(429, json={"error": {"status": "RESOURCE_EXHAUSTED"}})
        if event == "timeout":
            raise httpx.ReadTimeout("simulated", request=request)
        if event == "malformed":
            return httpx.Response(200, content=b"{")
        if event == 200:
            return httpx.Response(
                200,
                json={
                    "done": True,
                    "message": {"role": "assistant", "content": "ok"},
                    "prompt_eval_count": 2,
                    "eval_count": 1,
                },
            )
        assert isinstance(event, int)
        return httpx.Response(
            event,
            headers={"Retry-After": "86400"} if event == 429 else {},
            json={"error": "private upstream detail"},
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    return events


@pytest.mark.parametrize(
    ("events", "retries", "responses", "statuses"),
    [
        pytest.param([503], 1, [503], [[503]], id="revoked-during-backoff"),
        ([503, 200], 1, [200], [[503, 200]]),
        (["timeout", 200], 1, [200], [[504, 200]]),
        (["slow"], 0, [504], [[504]]),
        (["quota", 200], 1, [200], [[429, 200]]),
        ([400], 1, [502], [[502]]),
        ([401], 1, [502], [[502]]),
        ([429], 1, [429], [[429]]),
        (["malformed"], 1, [502], [[502]]),
        ([503, 503, 503], 0, [503, 503, 503, 503], [[503], [503], [503], []]),
    ],
)
async def test_scripted_faults(
    monkeypatch: pytest.MonkeyPatch,
    db_url: str,
    script: list[int | str],
    events: list[int | str],
    retries: int,
    responses: list[int],
    statuses: list[list[int]],
) -> None:
    script.extend(events)
    app = create_app(
        Settings.model_validate(
            {
                "database_url": db_url,
                "max_retries": retries,
                "attempt_timeout": 1,
                "request_timeout": 2,
            }
        )
    )
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client,
    ):
        factory = app.state.sessions
        alias = "fault" + uuid4().hex
        await register(factory, "ollama", alias, alias)
        key = await provision(factory, uuid4().hex, [alias])
        client.headers["Authorization"] = f"Bearer {key}"
        revoke_on_retry = events == [503]
        revoked = False
        if revoke_on_retry:
            sleep = asyncio.sleep

            async def revoke_during_backoff(seconds: float) -> None:
                nonlocal revoked
                if seconds == 0.25:
                    await revoke(factory, key)
                    revoked = True
                else:
                    await sleep(seconds)

            monkeypatch.setattr(asyncio, "sleep", revoke_during_backoff)
        try:
            for expected, attempts in zip(responses, statuses, strict=True):
                async with asyncio.timeout(4):
                    response = await client.post(
                        "/v1/chat/completions",
                        json={
                            "model": alias,
                            "messages": [{"role": "user", "content": uuid4().hex}],
                        },
                    )
                assert response.status_code == expected
                assert "private upstream detail" not in response.text
                if revoke_on_retry:
                    assert revoked
                    assert response.json()["error"]["code"] == "no_permitted_fallback"
                if not attempts:
                    assert response.json()["error"]["code"] == "circuit_open"
                async with factory.begin() as session:
                    rows = await session.execute(
                        text("""SELECT attempt_number,status FROM operational.request_attempts
                    WHERE request_id=:id ORDER BY attempt_number"""),
                        {"id": response.headers["x-request-id"]},
                    )
                    assert [tuple(row) for row in rows] == list(enumerate(attempts, 1))
            if len(responses) == 4:
                metrics = (await client.get("/metrics")).text
                assert 'gateway_provider_blocked{provider="ollama"} 1.0' in metrics
                assert alias not in metrics
            assert not script
        finally:
            if not revoked:
                await revoke(factory, key)
