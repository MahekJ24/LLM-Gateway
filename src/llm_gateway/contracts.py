"""The planned wire contract. No inference route is registered on the live app."""

from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeInt,
    field_validator,
    model_validator,
)
from pydantic.json_schema import models_json_schema

Name = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,127}$")]


class Wire(BaseModel):
    @field_validator(
        "strict", "additionalProperties", mode="before", check_fields=False
    )
    @classmethod
    def exact_boolean(cls, value: object) -> object:
        if type(value) is not bool:
            raise ValueError("Expected JSON boolean")
        return value

    model_config = ConfigDict(
        extra="forbid", strict=True, hide_input_in_errors=True, allow_inf_nan=False
    )


class Message(Wire):
    role: Literal["system", "user", "assistant"]
    content: str = Field(min_length=1, repr=False)


class Routing(Wire):
    task: Name | None = None
    privacy_policy: Literal["flexible", "provider_restricted", "local_only"] | None = (
        None
    )
    allowed_providers: list[Name] | None = Field(default=None, min_length=1)
    allow_fallback: bool | None = None

    @model_validator(mode="after")
    def restrictions(self) -> Self:
        if self.privacy_policy == "provider_restricted" and not self.allowed_providers:
            raise ValueError("provider_restricted requires an allowlist")
        return self


class StringProperty(Wire):
    type: Literal["string"]
    enum: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if "enum" in self.model_fields_set and (
            not self.enum or len(set(self.enum)) != len(self.enum)
        ):
            raise ValueError("Expected distinct string values")
        return self


class ScalarProperty(Wire):
    type: Literal["string", "number", "integer", "boolean"]


class ClosedObject(Wire):
    type: Literal["object"]
    properties: dict[Name, StringProperty | ScalarProperty] = Field(
        min_length=1, json_schema_extra={"additionalProperties": False}
    )
    required: list[Name]
    additionalProperties: Literal[False]

    @model_validator(mode="after")
    def all_required(self) -> Self:
        if (
            len(self.required) != len(self.properties)
            or set(self.required) != self.properties.keys()
        ):
            raise ValueError("Each property must be required exactly once")
        return self


class NamedSchema(Wire):
    name: Name
    strict: Literal[True]
    definition: ClosedObject = Field(alias="schema")


class JsonOutput(Wire):
    type: Literal["json_schema"]
    json_schema: NamedSchema


class TextOutput(Wire):
    type: Literal["text"] = "text"


class ChatRequest(Wire):
    model: str = Field(
        pattern=r"^[A-Za-z0-9_][A-Za-z0-9_.:-]*(/[A-Za-z0-9_][A-Za-z0-9_.:-]*)?$",
        max_length=256,
    )
    messages: list[Message] = Field(min_length=1, repr=False)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, gt=0)
    stream: Literal[False] = False
    routing: Routing | None = None
    response_format: TextOutput | JsonOutput = Field(
        default_factory=TextOutput, discriminator="type"
    )

    @field_validator("stream", mode="before")
    @classmethod
    def no_stream(cls, v: object) -> object:
        if v is not False:
            raise ValueError("Only non-streaming requests are supported")
        return v


class AssistantMessage(Wire):
    role: Literal["assistant"]
    content: str = Field(repr=False)


class Choice(Wire):
    index: NonNegativeInt
    message: AssistantMessage
    finish_reason: Literal["stop", "length", "content_filter"]


class Usage(Wire):
    prompt_tokens: NonNegativeInt | None
    completion_tokens: NonNegativeInt | None
    total_tokens: NonNegativeInt | None


class Metadata(Wire):
    request_id: str = Field(min_length=1)
    provider: Name
    latency_ms: float = Field(ge=0)


class ChatResponse(Wire):
    id: str = Field(min_length=1)
    object: Literal["chat.completion"]
    created: NonNegativeInt
    model: str = Field(min_length=1)
    choices: list[Choice] = Field(min_length=1)
    usage: Usage | None
    gateway: Metadata


class ErrorDetail(Wire):
    type: str
    code: str
    message: str
    request_id: str = Field(min_length=1)
    retryable: bool


class ErrorResponse(Wire):
    error: ErrorDetail


def planned_contract() -> dict[str, Any]:
    """Generate a standalone OpenAPI document without mounting an inference handler."""
    _, bundle = models_json_schema(
        [
            (ChatRequest, "validation"),
            (ChatResponse, "validation"),
            (ErrorResponse, "validation"),
        ],
        ref_template="#/components/schemas/{model}",
    )

    def body(name: str) -> dict[str, Any]:
        return {
            "content": {
                "application/json": {"schema": {"$ref": "#/components/schemas/" + name}}
            }
        }

    responses = {
        str(n): {"description": desc, **body("ErrorResponse")}
        for n, desc in [
            (400, "Invalid parameters"),
            (401, "Invalid key"),
            (403, "Policy denied"),
            (429, "Rate limited"),
            (500, "Accounting failure"),
            (502, "Provider output invalid"),
            (503, "No eligible provider available"),
            (504, "Deadline exceeded"),
        ]
    }
    responses["200"] = {"description": "Normalized completion", **body("ChatResponse")}
    return {
        "openapi": "3.1.0",
        "info": {
            "title": "LLM Gateway · Planned chat contract",
            "version": "1.0-draft",
        },
        "components": {
            "schemas": bundle["$defs"],
            "securitySchemes": {"gatewayKey": {"type": "http", "scheme": "bearer"}},
        },
        "paths": {
            "/v1/chat/completions": {
                "post": {
                    "summary": "Planned for Phase 1. No live inference.",
                    "security": [{"gatewayKey": []}],
                    "requestBody": {"required": True, **body("ChatRequest")},
                    "responses": responses,
                }
            }
        },
    }
