"""Translate provider wire formats behind one completion interface."""

import json
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx

from .config import Settings
from .contracts import ChatRequest, JsonOutput, StringProperty
from .reliability import retry_after


@dataclass(frozen=True)
class Completion:
    content: str = field(repr=False)
    input_tokens: int | None = None
    output_tokens: int | None = None
    finish: str = "stop"


class ProviderFailure(Exception):
    def __init__(self, code: str, status: int = 502, guidance: float = 0):
        super().__init__(code)
        self.code = code
        self.status = status
        self.guidance = guidance


class Adapter(Protocol):
    async def __call__(
        self,
        model: str,
        request: ChatRequest,
        client: httpx.AsyncClient,
        settings: Settings,
    ) -> Completion: ...


async def mock(
    model: str, request: ChatRequest, client: httpx.AsyncClient, settings: Settings
) -> Completion:
    fmt = request.response_format
    if not isinstance(fmt, JsonOutput):
        return Completion(request.messages[-1].content)
    values = {"string": "mock", "integer": 0, "number": 0.0, "boolean": False}
    return Completion(
        json.dumps(
            {
                name: prop.enum[0]
                if isinstance(prop, StringProperty)
                else values[prop.type]
                for name, prop in fmt.json_schema.definition.properties.items()
            },
            sort_keys=True,
        )
    )


async def post(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    response = await client.post(
        url, json=body, headers=headers, follow_redirects=False
    )
    if response.status_code != 200:
        code = {
            400: "provider_invalid_request",
            401: "provider_credentials",
            403: "provider_credentials",
            429: "provider_rate_limited",
            503: "provider_unavailable",
        }.get(response.status_code, "provider_error")
        raise ProviderFailure(
            code,
            response.status_code if response.status_code in (429, 503) else 502,
            retry_after(response.headers.get("retry-after"), time.time()),
        )
    data = response.json()
    if not isinstance(data, dict):
        raise ProviderFailure("provider_protocol")
    return data


async def ollama(
    model: str, request: ChatRequest, client: httpx.AsyncClient, settings: Settings
) -> Completion:
    if "cloud" in model.lower().split(":") or "-cloud" in model.lower():
        raise ProviderFailure("local_only", 403)
    body: dict[str, Any] = {
        "model": model,
        "messages": [m.model_dump() for m in request.messages],
        "stream": False,
    }
    body["options"] = {
        k: v
        for k, v in {
            "temperature": request.temperature,
            "num_predict": request.max_tokens,
        }.items()
        if v is not None
    }
    if isinstance(request.response_format, JsonOutput):
        body["format"] = request.response_format.json_schema.definition.model_dump()
    data = await post(client, settings.ollama_url + "/api/chat", body)
    if data.get("done") is not True or data["message"]["role"] != "assistant":
        raise ProviderFailure("provider_protocol")
    return Completion(
        data["message"]["content"],
        data.get("prompt_eval_count"),
        data.get("eval_count"),
        "length" if data.get("done_reason") == "length" else "stop",
    )


async def gemini(
    model: str, request: ChatRequest, client: httpx.AsyncClient, settings: Settings
) -> Completion:
    if not settings.gemini_api_key or not settings.gemini_api_key.get_secret_value():
        raise ProviderFailure("provider_credentials", 503)
    config: dict[str, Any] = {
        k: v
        for k, v in {
            "temperature": request.temperature,
            "maxOutputTokens": request.max_tokens,
        }.items()
        if v is not None
    }
    if isinstance(request.response_format, JsonOutput):
        config.update(
            responseMimeType="application/json",
            responseJsonSchema=request.response_format.json_schema.definition.model_dump(),
        )
    body: dict[str, Any] = {"generationConfig": config, "contents": []}
    for msg in request.messages:
        if msg.role == "system":
            if body["contents"]:
                raise ProviderFailure("unsupported_message_order", 400)
            body.setdefault("systemInstruction", {"parts": []})["parts"].append(
                {"text": msg.content}
            )
        else:
            body["contents"].append(
                {
                    "role": "model" if msg.role == "assistant" else "user",
                    "parts": [{"text": msg.content}],
                }
            )
    data = await post(
        client,
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        body,
        {"x-goog-api-key": settings.gemini_api_key.get_secret_value()},
    )
    result = data["candidates"][0]
    finish = {"STOP": "stop", "MAX_TOKENS": "length"}.get(result.get("finishReason"))
    if not finish:
        raise ProviderFailure("provider_blocked")
    usage = data.get("usageMetadata", {})
    output = usage.get("candidatesTokenCount")
    thoughts = usage.get("thoughtsTokenCount", 0)
    if type(thoughts) is not int or thoughts < 0:
        raise ProviderFailure("provider_protocol")
    if output is not None:
        if type(output) is not int or output < 0:
            raise ProviderFailure("provider_protocol")
        output += thoughts
    content = "".join(
        p["text"] for p in result["content"]["parts"] if not p.get("thought")
    )
    return Completion(
        content,
        usage.get("promptTokenCount"),
        output,
        finish,
    )


ADAPTERS: dict[str, Adapter] = {"mock": mock, "ollama": ollama, "gemini": gemini}


async def generate(
    provider: str,
    model: str,
    request: ChatRequest,
    client: httpx.AsyncClient,
    settings: Settings,
) -> Completion:
    try:
        result = await ADAPTERS[provider](model, request, client, settings)
        if not isinstance(result.content, str) or not result.content:
            raise ProviderFailure("provider_protocol")
        result.content.encode()
        for count in (result.input_tokens, result.output_tokens):
            if count is not None and (type(count) is not int or not 0 <= count < 2**63):
                raise ProviderFailure("provider_protocol")
        return result
    except httpx.TimeoutException:
        raise ProviderFailure("provider_timeout", 504) from None
    except httpx.HTTPError:
        raise ProviderFailure("provider_unavailable", 503) from None
    except (
        TypeError,
        ValueError,
        IndexError,
        KeyError,
        AttributeError,
        RecursionError,
    ):
        raise ProviderFailure("provider_protocol") from None
