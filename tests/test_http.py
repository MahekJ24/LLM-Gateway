from collections.abc import AsyncIterator
from uuid import uuid4

import pytest
from httpx import ASGITransport, AsyncClient


@pytest.fixture
async def offline() -> AsyncIterator[tuple[AsyncClient, str]]:
    from llm_gateway.config import Settings
    from llm_gateway.main import create_app

    token = uuid4().hex
    settings = Settings(
        database_url=f"postgresql+asyncpg://user:{token}@127.0.0.1:1/test"
    )
    app = create_app(settings)
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        yield client, token


async def test_offline_liveness_and_traceable_errors(
    offline: tuple[AsyncClient, str], caplog: pytest.LogCaptureFixture
) -> None:
    from llm_gateway.contracts import ErrorResponse

    client, token = offline
    live = await client.get("/health/live")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert live.headers["x-request-id"]
    ready = await client.get("/health/ready")
    assert ready.status_code == 503
    missing = await client.post(
        "/v1/chat/completions",
        json={"model": "demo", "messages": [{"role": "user", "content": token}]},
    )
    assert missing.status_code == 401
    for response in (ready, missing):
        error = ErrorResponse.model_validate(response.json()).error
        assert str(error.request_id) == response.headers["x-request-id"]
        assert token not in response.text
    assert len({r.headers["x-request-id"] for r in (live, ready, missing)}) == 3
    assert (await client.get("/health/live")).status_code == 200
    assert token not in caplog.text


async def test_live_docs_expose_chat(
    offline: tuple[AsyncClient, str],
) -> None:
    client, _ = offline
    assert (await client.get("/docs")).status_code == 200
    assert (await client.get("/redoc")).status_code == 200
    paths = (await client.get("/openapi.json")).json()["paths"]
    assert {"/health/live", "/health/ready"} <= paths.keys()
    assert "post" in paths["/v1/chat/completions"]
    assert paths["/v1/chat/completions"]["post"].get("security")
    contract = (await client.get("/contract/openapi.json")).json()
    operation = contract["paths"]["/v1/chat/completions"]["post"]
    assert operation["responses"] == paths["/v1/chat/completions"]["post"]["responses"]
    assert "200" in operation["responses"]
    for code, detail in operation["responses"].items():
        if code.startswith(("4", "5")):
            ref = detail["content"]["application/json"]["schema"]["$ref"]
            assert ref == "#/components/schemas/ErrorResponse", code
    assert operation.get("security") or contract.get("security")
    assert "application/json" in operation["requestBody"]["content"]


async def test_metric_labels_exclude_unknown_paths_and_credentials(
    offline: tuple[AsyncClient, str],
) -> None:
    client, token = offline
    await client.get(
        f"/does-not-exist/{token}", headers={"Authorization": f"Bearer {token}"}
    )
    metrics = await client.get("/metrics")
    assert metrics.status_code == 200
    assert "# TYPE" in metrics.text
    assert token not in metrics.text


async def test_demo_root_links_live_status_and_docs(
    offline: tuple[AsyncClient, str],
) -> None:
    client, _ = offline
    demo = await client.get("/")
    assert demo.status_code == 200
    assert "text/html" in demo.headers["content-type"]
    assert all(
        route in demo.text for route in ["/docs", "/health/live", "/health/ready"]
    )


async def test_revision_mismatch_and_recovery(
    offline: tuple[AsyncClient, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from llm_gateway import db

    client, _ = offline
    probe_results = iter((False, True))

    async def check_database(engine: object) -> bool:
        return next(probe_results)

    monkeypatch.setattr(db, "ready", check_database)
    mismatch = await client.get("/health/ready")
    assert mismatch.status_code == 503
    assert mismatch.json()["error"]["retryable"] is True
    assert (await client.get("/health/live")).status_code == 200
    recovered = await client.get("/health/ready")
    assert recovered.status_code == 200
    assert recovered.json()["revision"] == db.HEAD


async def test_traceback_content_stays_out_of_responses_and_gateway_logs(
    offline: tuple[AsyncClient, str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    from prometheus_client import CollectorRegistry

    from llm_gateway import main

    client, token = offline
    caplog.set_level(logging.INFO, logger=main.log.name)

    def broken_metrics(registry: CollectorRegistry) -> None:
        raise RuntimeError(token)

    monkeypatch.setattr(main, "generate_latest", broken_metrics)
    response = await client.get("/metrics")
    assert response.status_code == 500
    assert response.headers["x-request-id"] == response.json()["error"]["request_id"]
    assert token not in response.text + caplog.text
    assert (await client.get("/health/live")).status_code == 200
