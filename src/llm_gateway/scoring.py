"""Deterministic, local-only scoring. No model judge or remote embedding calls."""

import json
from decimal import Decimal
from typing import Literal, Self

from pydantic import Field, model_validator

from .contracts import ChatRequest, JsonOutput, Name, Wire
from .gateway import unique_object, valid_output


class Case(Wire):
    id: Name
    prompt: str = Field(min_length=1, max_length=32000, repr=False)
    expected: str = Field(default="", max_length=32000, repr=False)
    evaluator: Literal[
        "exact", "contains", "prefix", "json", "schema", "reference", "similarity"
    ]
    threshold: float = Field(default=0.8, gt=0, le=1)
    response_format: JsonOutput | None = None
    task: Name | None = None
    tags: list[Name] = Field(default_factory=list, max_length=32)
    metadata: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def criteria(self) -> Self:
        if self.evaluator == "schema" and self.response_format is None:
            raise ValueError("Missing schema")
        if self.evaluator not in ("json", "schema") and not self.expected.strip():
            raise ValueError("Missing reference")
        return self


class Dataset(Wire):
    name: str = Field(min_length=1, max_length=80, pattern=r"\S")
    description: str = Field(default="", max_length=500)
    cases: list[Case] = Field(min_length=1, max_length=100)
    allowed_providers: list[Literal["mock", "ollama", "gemini"]] = Field(
        default=["mock", "ollama"], min_length=1, max_length=3
    )

    @model_validator(mode="after")
    def distinct(self) -> Self:
        if len({c.id for c in self.cases}) != len(self.cases) or len(
            set(self.allowed_providers)
        ) != len(self.allowed_providers):
            raise ValueError("Repeated IDs or providers")
        return self

    def chat(self, case: Case, model: str) -> ChatRequest:
        return ChatRequest.model_validate(
            {
                "model": model,
                "messages": [{"role": "user", "content": case.prompt}],
                "temperature": 0,
                "max_tokens": 256,
                "routing": {
                    "privacy_policy": "provider_restricted"
                    if "gemini" in self.allowed_providers
                    else "local_only",
                    "allowed_providers": self.allowed_providers,
                    "allow_fallback": False,
                    **({"task": case.task} if case.task else {}),
                },
                "response_format": case.response_format or {"type": "text"},
            }
        )


def invalid_constant(value: str) -> None:
    raise ValueError


def score(case: Case, output: str) -> float:
    kind = case.evaluator
    if kind == "schema":
        return float(
            valid_output(
                Dataset(name="check", cases=[case]).chat(case, "mock/echo"), output
            )
        )
    if kind == "json":
        try:
            json.loads(
                output,
                object_pairs_hook=unique_object,
                parse_constant=invalid_constant,
                parse_float=Decimal,
            )
        except (ValueError, RecursionError, ArithmeticError):
            return 0
        return 1
    if kind == "exact":
        return float(output == case.expected)
    if kind == "contains":
        return float(case.expected.casefold() in output.casefold())
    if kind == "prefix":
        return float(output.startswith(case.expected))
    left, right = output.casefold().split(), case.expected.casefold().split()
    if kind == "reference":
        return float(left == right)
    return len(set(left) & set(right)) / len(set(left) | set(right))
