"""Policy and fallback selection is pure. No provider network is needed."""

from dataclasses import replace
from uuid import uuid4

import pytest

from llm_gateway.config import Settings
from llm_gateway.contracts import ChatRequest
from llm_gateway.registry import Grant, Model

A = Model("ollama/a", "ollama", "a", 4096, True)
B = Model("ollama/b", "ollama", "b", 4096, True)
C = Model("gemini/c", "gemini", "c", 4096, True)
FLEX = Grant("app", "flexible", ())
LOCAL = Grant("app", "local_only", ())


def req(model: str = "auto", **routing: object) -> ChatRequest:
    return ChatRequest.model_validate(
        {
            "model": model,
            "messages": [{"role": "user", "content": uuid4().hex}],
            "routing": routing,
        }
    )


def test_gemini_proxy_explicit_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://localhost/test")
    monkeypatch.delenv("GEMINI_USE_ENV_PROXY", raising=False)
    assert Settings.from_env().gemini_use_env_proxy is False
    monkeypatch.setenv("GEMINI_USE_ENV_PROXY", "true")
    assert Settings.from_env().gemini_use_env_proxy is True


@pytest.mark.parametrize(
    ("request_model", "routing", "cross", "expected"),
    [
        (A.id, {}, True, [A]),
        (A.id, {"allow_fallback": True}, False, [A, B]),
        (A.id, {"allow_fallback": True}, True, [A, C, B]),
        ("auto", {}, False, [A, B]),
        ("auto", {}, True, [A, C, B]),
        ("auto", {"allow_fallback": False}, True, [A]),
        ("auto", {"privacy_policy": "local_only"}, True, [A, B]),
        (
            "auto",
            {"privacy_policy": "provider_restricted", "allowed_providers": ["gemini"]},
            False,
            [C],
        ),
    ],
)
def test_provider_transition(
    request_model: str, routing: dict[str, object], cross: bool, expected: list[Model]
) -> None:
    from llm_gateway.routing import plan

    assert (
        plan(req(request_model, **routing), FLEX, [A, C, B], cross_provider=cross)
        == expected
    )


def test_denied_manual_primary_never_substituted() -> None:
    from llm_gateway.routing import plan

    assert (
        plan(
            req(C.id, allow_fallback=True, privacy_policy="flexible"),
            LOCAL,
            [C, A],
            cross_provider=True,
        )
        == []
    )
    assert plan(req(privacy_policy="flexible"), LOCAL, [C, A], cross_provider=True) == [
        A
    ]


@pytest.mark.parametrize(
    "grant",
    [
        Grant("a", "invalid", ()),
        Grant("a", "provider_restricted", ()),
        Grant("a", "provider_restricted", ("gemini",)),
    ],
)
def test_deny_invalid_or_disjoint_policy(grant: Grant) -> None:
    from llm_gateway.routing import plan

    assert (
        plan(req(privacy_policy="local_only"), grant, [A, C], cross_provider=True) == []
    )


def test_validate_fallback_capability_and_context() -> None:
    from llm_gateway.routing import plan

    payload = req().model_dump(exclude_unset=True)
    payload["response_format"] = {
        "type": "json_schema",
        "json_schema": {
            "name": "value",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {"n": {"type": "integer"}},
                "required": ["n"],
                "additionalProperties": False,
            },
        },
    }
    candidates = [A, replace(C, structured=False), replace(B, context_limit=2)]
    assert plan(
        ChatRequest.model_validate(payload), FLEX, candidates, cross_provider=True
    ) == [A]


@pytest.mark.parametrize("opt_in", [False, True])
async def test_hosted_proxy_never_receives_local_requests(
    monkeypatch: pytest.MonkeyPatch, opt_in: bool
) -> None:
    import httpx
    from httpx import AsyncClient, AsyncHTTPTransport, Request, Response

    from llm_gateway.main import create_app

    proxy_url = "http://127.0.0.1:13001"
    monkeypatch.setenv("HTTPS_PROXY", proxy_url)
    monkeypatch.setenv("HTTP_PROXY", proxy_url)
    monkeypatch.setenv("ALL_PROXY", proxy_url)
    marked = set()

    class SpyTransport(AsyncHTTPTransport):
        def __init__(self, **kwargs: object) -> None:
            if kwargs.get("proxy") == proxy_url:
                marked.add(id(self))
            super().__init__(trust_env=False)

    seen: list[tuple[str, bool]] = []

    async def record(self: AsyncHTTPTransport, request: Request) -> Response:
        seen.append((request.url.host, id(self) in marked))
        return Response(204)

    monkeypatch.setattr(AsyncHTTPTransport, "handle_async_request", record)
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", SpyTransport)
    app = create_app(
        Settings.model_validate(
            {
                "database_url": "postgresql+asyncpg://localhost/test",
                "gemini_use_env_proxy": opt_in,
            }
        )
    )
    async with app.router.lifespan_context(app):
        client: AsyncClient = app.state.client
        await client.get("http://127.0.0.1:11434/api/tags")
        await client.get("https://generativelanguage.googleapis.com/v1beta/models")
        assert seen == [
            ("127.0.0.1", False),
            ("generativelanguage.googleapis.com", opt_in),
        ]


def test_task_tags_and_cost_cap_are_mandatory() -> None:
    from llm_gateway.routing import plan

    cheap = replace(A, tasks=("summary",), cost_micros=10)
    expensive = replace(B, cost_micros=11)
    capped = replace(FLEX, max_cost_micros=10)
    choices = [expensive, C, cheap]
    assert plan(req(task="summary"), capped, choices, cross_provider=True) == [cheap]
    assert plan(req(task="image"), capped, choices, cross_provider=True) == []
    assert plan(req(), capped, choices, cross_provider=True) == []
    assert plan(req(A.id, task="image", allow_fallback=True), FLEX, [cheap, B]) == []
    assert plan(req(), FLEX, [C]) == [C]
