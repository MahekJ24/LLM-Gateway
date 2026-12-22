import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient, AsyncHTTPTransport, Request, Response
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from llm_gateway.config import Settings
from llm_gateway.contracts import ChatResponse, ErrorResponse
from llm_gateway.db import create_engine, session_factory
from llm_gateway.main import create_app


async def test_phase_one_tables(db_url: str) -> None:
    engine = create_engine(Settings(database_url=db_url))
    try:
        async with engine.connect() as db:
            for table in (
                "config.api_keys",
                "operational.requests",
                "operational.request_attempts",
            ):
                assert await db.scalar(
                    text("SELECT to_regclass(:table)"), {"table": table}
                )
    finally:
        await engine.dispose()


async def test_registry_hash_and_revoke(db_url: str) -> None:
    from llm_gateway.registry import provision, revoke

    engine = create_engine(Settings(database_url=db_url))
    factory = session_factory(engine)
    try:
        key = await provision(factory, uuid4().hex, ["demo"])
        async with factory.begin() as session:
            hashes = list(
                await session.scalars(text("SELECT key_hash FROM config.api_keys"))
            )
            assert key and hashes and not any(key in str(value) for value in hashes)
        await revoke(factory, key)
    finally:
        await engine.dispose()


Factory = async_sessionmaker[AsyncSession]
Gateway = tuple[AsyncClient, Factory]
CHAT = "/v1/chat/completions"


@pytest.fixture
async def gateway(
    db_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Gateway]:
    async def reject_network(self: AsyncHTTPTransport, request: Request) -> Response:
        pytest.fail("The deterministic gateway suite may not call real providers")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", reject_network)

    app = create_app(
        Settings.model_validate(
            {
                "database_url": db_url,
                "gemini_api_key": uuid4().hex,
                "pool_size": 1,
                "max_overflow": 0,
                "pool_timeout": 1,
            }
        )
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client, app.state.sessions


def payload(model: str, message: str) -> dict[str, Any]:
    return {"model": model, "messages": [{"role": "user", "content": message}]}


def schema_format() -> dict[str, Any]:
    return {
        "type": "json_schema",
        "json_schema": {
            "name": "result",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"label": {"type": "string", "enum": ["accepted"]}},
                "required": ["label"],
                "additionalProperties": False,
            },
        },
    }


def assert_error(response: Response, status: int) -> None:
    assert response.status_code == status
    error = ErrorResponse.model_validate(response.json()).error
    assert error.request_id == response.headers["x-request-id"]


async def test_manual_gateway_redaction_history_and_revocation(
    gateway: Gateway, caplog: pytest.LogCaptureFixture
) -> None:
    from llm_gateway.registry import provision, revoke

    caplog.set_level(logging.INFO)
    client, factory = gateway
    key = await provision(factory, uuid4().hex, ["demo"])
    client.headers["Authorization"] = f"Bearer {key}"
    message = uuid4().hex
    for model in ("demo", "mock/echo"):
        response = await client.post(CHAT, json=payload(model, message))
        assert response.status_code == 200
        result = ChatResponse.model_validate(response.json())
        assert result.gateway.provider == "mock"
        assert result.gateway.request_id == response.headers["x-request-id"]
        async with factory.begin() as session:
            params = {"id": result.gateway.request_id}
            status, record = (
                await session.execute(
                    text(
                        "SELECT status, row_to_json(r)::text FROM operational.requests r WHERE id=:id"
                    ),
                    params,
                )
            ).one()
            assert status == 200
            attempt, detail = (
                await session.execute(
                    text(
                        "SELECT attempt_number, row_to_json(a)::text FROM operational.request_attempts a WHERE request_id=:id"
                    ),
                    params,
                )
            ).one()
            assert attempt == 1
            assert not any(value in record + detail for value in (message, key))

    assert_error(await client.post(CHAT, json=payload("auto", message)), 400)
    assert_error(await client.post(CHAT, json=payload("unknown", message)), 403)
    invalid = await client.post(
        CHAT, json={**payload("demo", message), "unrecognized": message}
    )
    assert_error(invalid, 400)
    await revoke(factory, key)
    assert_error(await client.post(CHAT, json=payload("demo", message)), 401)
    metrics = await client.get("/metrics")
    assert not any(
        value in metrics.text + invalid.text + caplog.text for value in (message, key)
    )


async def test_strict_schema_response(gateway: Gateway) -> None:
    from llm_gateway.registry import provision, revoke

    client, factory = gateway
    key = await provision(factory, uuid4().hex, ["demo"])
    client.headers["Authorization"] = f"Bearer {key}"
    response = await client.post(
        CHAT, json={**payload("demo", uuid4().hex), "response_format": schema_format()}
    )
    assert response.status_code == 200
    result = ChatResponse.model_validate(response.json())
    assert json.loads(result.choices[0].message.content) == {"label": "accepted"}
    await revoke(factory, key)


async def test_policy_intersection_denies_before_network(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_gateway.registry import provision, register, revoke

    client, factory = gateway
    calls: list[str] = []

    async def forbidden(self: AsyncHTTPTransport, request: Request) -> Response:
        calls.append(request.url.host)
        raise AssertionError("Network is forbidden for this destination")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", forbidden)
    alias = "alias" + uuid4().hex
    await register(factory, "gemini", alias, alias)
    for policy, permission, routing in [
        ("local_only", alias, {"privacy_policy": "flexible", "allow_fallback": True}),
        ("flexible", alias, {"privacy_policy": "local_only"}),
        (
            "flexible",
            alias,
            {"privacy_policy": "provider_restricted", "allowed_providers": ["mock"]},
        ),
        ("flexible", "demo", {}),
    ]:
        key = await provision(factory, uuid4().hex, [permission], policy=policy)
        client.headers["Authorization"] = f"Bearer {key}"
        forbidden_response = await client.post(
            CHAT, json={**payload(alias, uuid4().hex), "routing": routing}
        )
        assert_error(forbidden_response, 403)
        if isinstance(routing, dict) and routing.get("privacy_policy") == "local_only":
            async with factory.begin() as session:
                assert (
                    await session.scalar(
                        text("SELECT policy FROM operational.requests WHERE id=:id"),
                        {"id": forbidden_response.headers["x-request-id"]},
                    )
                    == "local_only"
                )
        await revoke(factory, key)
    restricted = await provision(
        factory, uuid4().hex, [alias], policy="provider_restricted", providers=["mock"]
    )
    client.headers["Authorization"] = f"Bearer {restricted}"
    attempt = await client.post(
        CHAT,
        json={**payload(alias, uuid4().hex), "routing": {"privacy_policy": "flexible"}},
    )
    assert_error(attempt, 403)
    await revoke(factory, restricted)
    assert not calls


async def test_cli_issue_and_revoke(db_url: str, gateway: Gateway) -> None:
    client, _ = gateway

    async def run(*args: str, key: str = "") -> str:
        result = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "llm_gateway.cli", *args],
            input=key + "\n",
            env={**os.environ, "DATABASE_URL": db_url, "PYTHONPATH": "src"},
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert result.returncode == 0
        assert not key or key not in result.stdout + result.stderr
        return result.stdout.strip()

    alias = "alias" + uuid4().hex
    await run("register", "ollama", alias, alias)
    await run("disable", "model", alias)
    async with gateway[1].begin() as session:
        assert (
            await session.scalar(
                text("SELECT enabled FROM config.models WHERE alias=:a"), {"a": alias}
            )
            is False
        )
    await run("enable", "model", alias)
    key = await run("issue", uuid4().hex, alias, "demo")
    assert len(key.split()) == 1
    client.headers["Authorization"] = f"Bearer {key}"
    message = uuid4().hex
    response = await client.post(CHAT, json=payload("demo", message))
    assert response.status_code == 200
    history = await run("history", key=key)
    assert response.headers["x-request-id"] in history
    assert message not in history
    other = await run("issue", uuid4().hex, "demo")
    assert response.headers["x-request-id"] not in await run("history", key=other)
    await run("revoke", key=other)
    await run("revoke", key=key)
    assert_error(await client.post(CHAT, json=payload("demo", message)), 401)


async def test_adapter_schema_mismatch_preserves_failure_and_privacy(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from llm_gateway.registry import provision, register, revoke

    caplog.set_level(logging.INFO)
    client, factory = gateway
    alias = "model" + uuid4().hex
    await register(factory, "ollama", alias, alias)
    key = await provision(factory, uuid4().hex, [alias])
    client.headers["Authorization"] = f"Bearer {key}"
    untrusted_output = uuid4().hex
    calls: list[str] = []

    async def invalid_result(self: AsyncHTTPTransport, request: Request) -> Response:
        calls.append(request.url.path)
        # A one-slot pool makes it impossible to read this row if the service
        # holds a connection while awaiting the provider.
        async with factory.begin() as session:
            pending = await session.scalar(
                text(
                    "SELECT count(*) FROM operational.request_attempts WHERE model_id=:id AND finished_at IS NULL"
                ),
                {"id": "ollama/" + alias},
            )
            assert pending == 1
        return Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": json.dumps({"label": untrusted_output}),
                },
                "done": True,
                "prompt_eval_count": 4,
                "eval_count": 3,
            },
        )

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", invalid_result)
    message = uuid4().hex
    response = await client.post(
        CHAT, json={**payload(alias, message), "response_format": schema_format()}
    )
    assert_error(response, 502)
    assert calls == ["/api/chat"]
    async with factory.begin() as session:
        status = await session.scalar(
            text("SELECT status FROM operational.requests WHERE id=:id"),
            {"id": response.headers["x-request-id"]},
        )
        assert status == 502
    assert not any(
        value in caplog.text + response.text
        for value in (untrusted_output, message, key)
    )
    await revoke(factory, key)


async def test_context_or_capability_denied_before_attempt(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_gateway.registry import provision, register, revoke

    client, factory = gateway
    calls: list[str] = []

    async def forbidden(self: AsyncHTTPTransport, request: Request) -> Response:
        calls.append(request.url.host)
        raise AssertionError("Rejected requests cannot contact providers")

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", forbidden)
    alias = "alias" + uuid4().hex
    await register(factory, "ollama", alias, alias, context=256, structured=False)
    key = await provision(factory, uuid4().hex, [alias])
    client.headers["Authorization"] = f"Bearer {key}"
    for options in ({"response_format": schema_format()}, {"max_tokens": 1024}):
        response = await client.post(
            CHAT, json={**payload(alias, uuid4().hex), **options}
        )
        assert_error(response, 400)
        async with factory.begin() as session:
            assert (
                await session.scalar(
                    text(
                        "SELECT count(*) FROM operational.request_attempts WHERE request_id=:id"
                    ),
                    {"id": response.headers["x-request-id"]},
                )
                == 0
            )
    await revoke(factory, key)
    assert not calls


async def test_failed_accounting_never_replays_inference(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from sqlalchemy import event
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncEngine

    from llm_gateway.registry import provision, register, revoke

    client, factory = gateway
    alias = "alias" + uuid4().hex
    await register(factory, "ollama", alias, alias)
    key = await provision(factory, uuid4().hex, [alias])
    client.headers["Authorization"] = f"Bearer {key}"
    answer = uuid4().hex
    calls: list[str] = []
    attempts: list[bool] = []

    async def successful(self: AsyncHTTPTransport, request: Request) -> Response:
        calls.append(request.url.path)
        return Response(
            200,
            json={
                "message": {"role": "assistant", "content": answer},
                "done": True,
                "prompt_eval_count": 3,
                "eval_count": 1,
            },
        )

    def fail_finalization(
        conn: object, cursor: object, statement: str, *args: object
    ) -> None:
        if statement.strip().lower().startswith("update operational.request_attempts"):
            attempts.append(True)
            raise OperationalError(None, None, RuntimeError(answer))

    async with factory() as session:
        engine = session.bind
        assert isinstance(engine, AsyncEngine)
    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", successful)
    event.listen(engine.sync_engine, "before_cursor_execute", fail_finalization)
    try:
        response = await client.post(CHAT, json=payload(alias, uuid4().hex))
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", fail_finalization)
        await revoke(factory, key)

    assert calls == ["/api/chat"]
    assert len(attempts) > 1
    assert_error(response, 500)
    assert response.json()["error"]["retryable"] is False
    assert answer not in response.text + caplog.text
    async with factory.begin() as session:
        assert (
            await session.scalar(
                text(
                    "SELECT count(*) FROM operational.request_attempts WHERE request_id=:id AND finished_at IS NULL"
                ),
                {"id": response.headers["x-request-id"]},
            )
            == 1
        )


async def test_provisioning_is_atomic_and_restricted_allowlists_fail_closed(
    gateway: Gateway,
) -> None:
    from llm_gateway.registry import provision, register, revoke

    _, factory = gateway
    name = uuid4().hex
    with pytest.raises(ValueError):
        await provision(factory, name, ["demo", "missing-" + name])
    async with factory.begin() as session:
        assert not await session.scalar(
            text("SELECT 1 FROM config.applications WHERE name=:n"), {"n": name}
        )
    with pytest.raises(ValueError):
        await provision(factory, name, ["demo"], policy="provider_restricted")
    key = await provision(
        factory, name, ["demo"], policy="provider_restricted", providers=["mock"]
    )
    await revoke(factory, key)
    for model in ("gemma:cloud", "gemma-cloud", "gemma-cloud:latest"):
        with pytest.raises(ValueError):
            await register(factory, "ollama", name + model, "test" + name)


async def test_disabled_model_and_expired_key(gateway: Gateway) -> None:
    from llm_gateway.registry import provision, register, revoke, set_enabled

    client, factory = gateway
    alias = "model" + uuid4().hex
    await register(factory, "ollama", alias, alias)
    key = await provision(factory, alias, [alias, "demo"])
    client.headers["Authorization"] = f"Bearer {key}"
    await set_enabled(factory, "model", alias, False)
    assert_error(await client.post(CHAT, json=payload(alias, uuid4().hex)), 403)
    async with factory.begin() as session:
        await session.execute(
            text("""
            UPDATE config.api_keys SET expires_at=now()-interval '1 minute'
            WHERE application_id=(SELECT id FROM config.applications WHERE name=:name)
            """),
            {"name": alias},
        )
    assert_error(await client.post(CHAT, json=payload("demo", uuid4().hex)), 401)
    await revoke(factory, key)


async def test_ambiguous_privacy_never_dispatches(
    gateway: Gateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_gateway.registry import provision, register, revoke

    client, factory = gateway
    alias = "model" + uuid4().hex
    await register(factory, "gemini", alias, alias)
    key = await provision(factory, uuid4().hex, [alias], policy="flexible")
    client.headers["Authorization"] = f"Bearer {key}"
    calls: list[str] = []

    async def forbidden(self: AsyncHTTPTransport, request: Request) -> Response:
        calls.append(request.url.host)
        return Response(503)

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", forbidden)
    body = json.dumps(payload(alias, uuid4().hex))[:-1]
    results = []
    try:
        for suffix in (
            ',"routing":{"privacy_policy":"local_only","privacy_policy":"flexible"}}',
            ',"routing":{"privacy_policy":"local_only"},"routing":{}}',
            ',"routing":{"privacy_policy":null}}',
            ',"routing":{"privacy_policy":"unknown"}}',
            ',"routing":',
        ):
            results.append(
                await client.post(
                    CHAT,
                    content=body + suffix,
                    headers={"Content-Type": "application/json"},
                )
            )
    finally:
        await revoke(factory, key)
    assert not calls
    for response in results:
        assert_error(response, 400)


async def test_missing_credentials_require_operator_action(db_url: str) -> None:
    from llm_gateway.registry import provision, register, revoke

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        factory = app.state.sessions
        alias = "model" + uuid4().hex
        await register(factory, "gemini", alias, alias)
        key = await provision(factory, uuid4().hex, [alias], policy="flexible")
        try:
            response = await client.post(
                CHAT,
                json=payload(alias, uuid4().hex),
                headers={"Authorization": f"Bearer {key}"},
            )
            assert_error(response, 503)
            assert response.json()["error"]["retryable"] is False
        finally:
            await revoke(factory, key)


async def test_cli_reconcile_keeps_unknown_usage_and_never_replays(
    db_url: str, gateway: Gateway
) -> None:
    from llm_gateway.registry import provision, revoke

    _, factory = gateway
    name, old, recent = (uuid4().hex for _ in range(3))
    key = await provision(factory, name, ["demo"])
    await revoke(factory, key)
    async with factory.begin() as session:
        for rid, age in ((old, 11), (recent, 1)):
            await session.execute(
                text("""
                INSERT INTO operational.requests (id,application_id,created_at,requested_model,model_id,policy,reason)
                SELECT :rid,id, now()-make_interval(mins=>:age), 'demo','mock/echo',policy,'manual'
                FROM config.applications WHERE name=:name
            """),
                {"rid": rid, "age": age, "name": name},
            )
            await session.execute(
                text("""
                INSERT INTO operational.request_attempts(request_id,attempt_number,model_id,created_at)
                SELECT id,1,model_id,created_at FROM operational.requests WHERE id=:rid
            """),
                {"rid": rid},
            )
    for _ in range(2):
        await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-m", "llm_gateway.cli", "reconcile"],
            env={**os.environ, "DATABASE_URL": db_url, "PYTHONPATH": "src"},
            capture_output=True,
            check=True,
            timeout=15,
        )
    async with factory.begin() as session:
        for rid, expected_finished in ((old, True), (recent, False)):
            result = (
                await session.execute(
                    text("""
                SELECT r.reason,r.status,r.finished_at,r.input_tokens,r.output_tokens,a.finished_at
                FROM operational.requests r JOIN operational.request_attempts a ON a.request_id=r.id
                WHERE r.id=:rid
            """),
                    {"rid": rid},
                )
            ).one()
            reason, status, finished, input_count, output_count, attempt_finished = (
                result
            )
            assert status is input_count is output_count is None
            assert (finished is not None) == expected_finished
            assert (attempt_finished is not None) == expected_finished
            if expected_finished:
                assert reason == "indeterminate"


@pytest.mark.parametrize(
    ("cross_provider", "revoke_while_waiting"),
    [(False, False), (True, False), (True, True)],
)
async def test_auto_outage_requires_provider_authorization(
    gateway: Gateway,
    monkeypatch: pytest.MonkeyPatch,
    cross_provider: bool,
    revoke_while_waiting: bool,
) -> None:
    from llm_gateway.registry import provision, register, revoke

    client, factory = gateway
    alias = "primary" + uuid4().hex
    await register(factory, "ollama", alias, alias)
    key = await provision(
        factory,
        uuid4().hex,
        [alias, "demo"],
        automatic=True,
        cross_provider=cross_provider,
    )
    calls: list[str] = []

    async def unavailable(self: AsyncHTTPTransport, request: Request) -> Response:
        calls.append(request.url.path)
        if revoke_while_waiting:
            await revoke(factory, key)
        return Response(503)

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", unavailable)
    try:
        response = await client.post(
            CHAT,
            json=payload("auto", uuid4().hex),
            headers={"Authorization": f"Bearer {key}"},
        )
        assert calls == ["/api/chat"]
        expected = [(1, f"ollama/{alias}", 503)]
        if cross_provider and not revoke_while_waiting:
            assert response.status_code == 200
            assert (
                ChatResponse.model_validate(response.json()).gateway.provider == "mock"
            )
            expected.append((2, "mock/echo", 200))
        else:
            assert_error(response, 503)
            assert response.json()["error"]["code"] == "no_permitted_fallback"
        async with factory.begin() as session:
            attempts = await session.execute(
                text("""SELECT attempt_number, model_id, status
                FROM operational.request_attempts WHERE request_id=:rid ORDER BY attempt_number"""),
                {"rid": response.headers["x-request-id"]},
            )
            assert [tuple(row) for row in attempts] == expected
            if revoke_while_waiting:
                blocked = await session.scalar(
                    text("SELECT blocked FROM operational.requests WHERE id=:rid"),
                    {"rid": response.headers["x-request-id"]},
                )
                assert "mock/echo=revalidation_failed" in blocked
    finally:
        if not revoke_while_waiting:
            await revoke(factory, key)
