import json
from uuid import uuid4

import pytest
from httpx import AsyncClient, MockTransport, Request, Response

from llm_gateway.config import Settings
from llm_gateway.contracts import ChatRequest


@pytest.mark.parametrize("provider", ["mock", "ollama", "gemini"])
async def test_normalized_completion(provider: str) -> None:
    from llm_gateway.providers import generate

    secret = uuid4().hex
    settings = Settings.model_validate(
        {
            "database_url": "postgresql+asyncpg://localhost/test",
            "gemini_api_key": secret,
        }
    )
    assert secret not in repr(settings)
    message = uuid4().hex
    req = ChatRequest.model_validate(
        {"model": "demo", "messages": [{"role": "user", "content": message}]}
    )
    reply = uuid4().hex

    def transport(request: Request) -> Response:
        assert provider != "mock"
        assert message in request.content.decode()
        assert secret not in str(request.url)
        if provider == "ollama":
            assert request.url.path == "/api/chat"
            assert json.loads(request.content)["stream"] is False
            return Response(
                200,
                json={
                    "message": {"role": "assistant", "content": reply},
                    "done": True,
                    "prompt_eval_count": 3,
                    "eval_count": 2,
                },
            )
        assert request.headers["x-goog-api-key"] == secret
        return Response(
            200,
            json={
                "candidates": [
                    {"content": {"parts": [{"text": reply}]}, "finishReason": "STOP"}
                ],
                "usageMetadata": {"promptTokenCount": 3, "candidatesTokenCount": 2},
            },
        )

    async with AsyncClient(transport=MockTransport(transport)) as client:
        output = await generate(provider, "echo", req, client, settings)
        if provider == "mock":
            assert output.content and output == await generate(
                provider, "echo", req, client, settings
            )
        else:
            assert output.content == reply
            assert (output.input_tokens, output.output_tokens) == (3, 2)


@pytest.mark.parametrize("provider", ["gemini", "ollama"])
@pytest.mark.parametrize("status", [200, 401, 503])
async def test_native_provider_failures_are_sanitized(
    provider: str, status: int
) -> None:
    from llm_gateway.providers import ProviderFailure, generate

    marker = uuid4().hex
    settings = Settings.model_validate(
        {
            "database_url": "postgresql+asyncpg://localhost/test",
            "gemini_api_key": uuid4().hex,
        }
    )
    chat = ChatRequest.model_validate(
        {"model": "demo", "messages": [{"role": "user", "content": marker}]}
    )

    def transport(request: Request) -> Response:
        return Response(status, json={"error": marker})

    async with AsyncClient(transport=MockTransport(transport)) as client:
        with pytest.raises(ProviderFailure) as raised:
            await generate(provider, "echo", chat, client, settings)
        assert raised.value.code
        assert marker not in str(raised.value)


async def test_gemini_native_fields_and_hidden_thoughts() -> None:
    from llm_gateway.providers import generate

    settings = Settings.model_validate(
        {
            "database_url": "postgresql+asyncpg://localhost/test",
            "gemini_api_key": uuid4().hex,
        }
    )
    system, answer, thought = (uuid4().hex for _ in range(3))
    request = ChatRequest.model_validate(
        {
            "model": "alias",
            "temperature": 0.5,
            "max_tokens": 20,
            "messages": [
                {"role": "system", "content": system},
                *[
                    {"role": role, "content": uuid4().hex}
                    for role in ["user", "assistant", "user"]
                ],
            ],
        }
    )

    def transport(http: Request) -> Response:
        assert http.url.host == "generativelanguage.googleapis.com"
        body = json.loads(http.content)
        assert body["systemInstruction"]["parts"] == [{"text": system}]
        assert [part["role"] for part in body["contents"]] == ["user", "model", "user"]
        assert body["generationConfig"]["maxOutputTokens"] == 20
        assert body["generationConfig"]["temperature"] == 0.5
        return Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "MAX_TOKENS",
                        "content": {
                            "parts": [
                                {"thought": True, "text": thought},
                                {"text": answer},
                            ]
                        },
                    }
                ]
            },
        )

    async with AsyncClient(transport=MockTransport(transport)) as client:
        output = await generate("gemini", "gemini-test", request, client, settings)
    assert output.content == answer
    assert output.finish == "length"
    assert output.input_tokens is None and output.output_tokens is None


async def test_ollama_redirect_cannot_forward_local_data() -> None:
    from llm_gateway.providers import ProviderFailure, generate

    settings = Settings(database_url="postgresql+asyncpg://localhost/test")
    request = ChatRequest.model_validate(
        {
            "model": "alias",
            "messages": [{"role": "user", "content": uuid4().hex}],
        }
    )
    hosts: list[str] = []

    def transport(http: Request) -> Response:
        hosts.append(http.url.host)
        return Response(307, headers={"location": "https://outside.invalid/"})

    async with AsyncClient(
        transport=MockTransport(transport), follow_redirects=True
    ) as client:
        with pytest.raises(ProviderFailure):
            await generate("ollama", "model", request, client, settings)
    assert hosts == ["127.0.0.1"]
