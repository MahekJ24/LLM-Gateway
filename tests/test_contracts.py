"""The HTTP contract must fail closed before a provider can see a request."""

import pytest
from pydantic import ValidationError


def payload() -> dict[str, object]:
    # Synthetic content only, generated locally.
    return {"model": "auto", "messages": [{"role": "user", "content": str(7 * 6)}]}


def test_selectors_and_gateway_extensions() -> None:
    from llm_gateway.contracts import ChatRequest

    for model in ("fast", "ollama/qwen", "auto"):
        request = ChatRequest.model_validate(
            {
                **payload(),
                "model": model,
                "routing": {
                    "task": "classification",
                    "privacy_policy": "local_only",
                    "allow_fallback": False,
                },
            }
        )
        assert request.model == model


@pytest.mark.parametrize(
    "change",
    [
        {"model": " "},
        {"messages": []},
        {"messages": [{"role": "unknown", "content": "x"}]},
        {"stream": True},
        {"tools": []},
        {"routing": {"privacy_policy": "unknown"}},
        {"routing": {"allow_fallback": "true"}},
        {"routing": {"privacy_policy": "provider_restricted"}},
        {"temperature": -1},
    ],
)
def test_reject_unsupported_or_ambiguous_input(change: dict[str, object]) -> None:
    from llm_gateway.contracts import ChatRequest

    with pytest.raises(ValidationError):
        ChatRequest.model_validate({**payload(), **change})


@pytest.mark.parametrize(
    "schema, valid",
    [
        ({"type": "string", "enum": ["ok", "error"]}, True),
        ({"type": "string"}, True),
        ({"type": "boolean"}, True),
        ({"type": "number"}, True),
        ({"type": "integer"}, True),
        ({"type": "unsupported"}, False),
        ({"type": "string", "enum": ["ok", "ok"]}, False),
        ({"type": "string", "pattern": ".*"}, False),
        ({"$ref": "https://example.invalid/schema.json"}, False),
    ],
)
def test_structured_output_contract(schema: dict[str, object], valid: bool) -> None:
    from llm_gateway.contracts import ChatRequest

    data = {
        **payload(),
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "result",
                "strict": True,
                "schema": {
                    "type": "object",
                    "properties": {"status": schema},
                    "required": ["status"],
                    "additionalProperties": False,
                },
            },
        },
    }
    if valid:
        assert (
            ChatRequest.model_validate(data).model_dump(by_alias=True)[
                "response_format"
            ]
            == data["response_format"]
        )
    else:
        with pytest.raises(ValidationError):
            ChatRequest.model_validate(data)


def test_unknown_usage_is_not_zero() -> None:
    from uuid import uuid4

    from llm_gateway.contracts import ChatResponse

    response = ChatResponse.model_validate(
        {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 1,
            "model": "ollama/qwen",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": str(7 * 6)},
                    "finish_reason": "stop",
                }
            ],
            "usage": None,
            "gateway": {
                "request_id": str(uuid4()),
                "provider": "ollama",
                "latency_ms": 5,
            },
        }
    )
    assert response.usage is None


@pytest.mark.parametrize(
    "strict,additional", [(1, False), (True, 0), (True, True), (False, False)]
)
def test_json_schema_flags_require_literal_booleans(
    strict: object, additional: object
) -> None:
    from llm_gateway.contracts import ChatRequest

    with pytest.raises(ValidationError):
        ChatRequest.model_validate(
            {
                **payload(),
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "result",
                        "strict": strict,
                        "schema": {
                            "type": "object",
                            "properties": {"n": {"type": "integer"}},
                            "required": ["n"],
                            "additionalProperties": additional,
                        },
                    },
                },
            }
        )


def test_proposed_api_exposes_only_normalized_errors() -> None:
    from llm_gateway.contracts import planned_contract

    responses = planned_contract()["paths"]["/v1/chat/completions"]["post"]["responses"]
    for code, detail in responses.items():
        if code.startswith(("4", "5")):
            ref = detail["content"]["application/json"]["schema"]["$ref"]
            assert ref == "#/components/schemas/ErrorResponse", code
