"""Service-owned transaction boundaries for a single manual inference."""

import asyncio
import json
import math
import time
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import providers, registry
from .config import Settings
from .contracts import ChatRequest, ChatResponse, JsonOutput, StringProperty


class Rejected(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code
        super().__init__(code)


def effective_policy(req: ChatRequest, app: registry.Grant) -> str:
    hints = req.routing
    policies = (app.policy, hints.privacy_policy if hints else None)
    if "local_only" in policies:
        return "local_only"
    if (
        "provider_restricted" in policies
        or app.providers
        or (hints and hints.allowed_providers)
    ):
        return "provider_restricted"
    return "flexible"


def check(
    req: ChatRequest, app: registry.Grant, model: registry.Model | None
) -> Rejected | None:
    if req.model == "auto":
        return Rejected(400, "automatic_routing_unavailable")
    if model is None:
        return Rejected(403, "model_not_permitted")
    hints = req.routing
    provider = model.provider
    if app.policy not in {"flexible", "provider_restricted", "local_only"} or (
        app.policy == "provider_restricted" and not app.providers
    ):
        return Rejected(403, "policy_invalid")
    if app.providers and provider not in app.providers:
        return Rejected(403, "provider_restricted")
    if hints and hints.allowed_providers and provider not in hints.allowed_providers:
        return Rejected(403, "provider_restricted")
    if effective_policy(req, app) == "local_only" and provider not in {
        "mock",
        "ollama",
    }:
        return Rejected(403, "local_only")
    if isinstance(req.response_format, JsonOutput) and not model.structured:
        return Rejected(400, "unsupported_output")
    # Conservative byte budget until provider tokenization is available.
    budget = sum(len(m.content.encode()) + 8 for m in req.messages) + (
        req.max_tokens or 1
    )
    if isinstance(req.response_format, JsonOutput):
        budget += len(req.response_format.model_dump_json(by_alias=True).encode())
    if budget > model.context_limit:
        return Rejected(400, "context_limit")
    return None


def unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate key")
    return values


def valid_output(req: ChatRequest, content: str) -> bool:
    if not isinstance(req.response_format, JsonOutput):
        return True
    schema = req.response_format.json_schema.definition
    try:
        values = json.loads(content, object_pairs_hook=unique_object)
    except (ValueError, RecursionError):
        return False
    if not isinstance(values, dict) or values.keys() != schema.properties.keys():
        return False
    kinds = {
        "string": (str,),
        "integer": (int,),
        "boolean": (bool,),
        "number": (int, float),
    }
    for name, prop in schema.properties.items():
        value = values[name]
        if (
            type(value) not in kinds[prop.type]
            or isinstance(value, float)
            and not math.isfinite(value)
        ):
            return False
        if isinstance(prop, StringProperty) and value not in prop.enum:
            return False
    return True


async def begin(
    factory: registry.Factory, key: str, req: ChatRequest, rid: str
) -> registry.Model:
    async with factory.begin() as s:
        grant = await registry.authenticate(s, key)
        if not grant:
            raise Rejected(401, "invalid_key")
        model = await registry.resolve(s, key, req.model)
        error = check(req, grant, model)
        await s.execute(
            text("""INSERT INTO operational.requests
            (id, application_id, requested_model, model_id, policy, reason,status,finished_at)
            VALUES (:id,:app,:requested,:model,:policy,:reason,:status,
             CASE WHEN :blocked THEN now() END)"""),
            {
                "id": rid,
                "app": grant.app,
                "requested": req.model if model else "unresolved",
                "model": model.id if model else None,
                "policy": effective_policy(req, grant),
                "reason": error.code if error else "manual",
                "status": error.status if error else None,
                "blocked": bool(error),
            },
        )
        if not error and model:
            await s.execute(
                text("""INSERT INTO operational.request_attempts
                (request_id,attempt_number,model_id) VALUES (:id,1,:model)"""),
                {"id": rid, "model": model.id},
            )
    if error:
        raise error
    assert model
    return model


async def finalize(factory: registry.Factory, values: dict[str, Any]) -> None:
    # Repeating these assignments after an uncertain commit cannot add usage twice.
    assignments = """ SET status=:status,reason=:reason,input_tokens=:i,output_tokens=:o,
                   finished_at=coalesce(finished_at,now()),latency_ms=:latency """
    for attempt in range(2):
        try:
            async with asyncio.timeout(5), factory.begin() as s:
                for table, predicate, latency in [
                    (
                        "request_attempts",
                        "request_id=:id AND attempt_number=1",
                        values["provider_ms"],
                    ),
                    ("requests", "id=:id", values["total_ms"]),
                ]:
                    query = f"UPDATE operational.{table} {assignments} WHERE {predicate} RETURNING true"
                    if not await s.scalar(text(query), {**values, "latency": latency}):
                        raise Rejected(500, "accounting_unconfirmed")
            return
        except (SQLAlchemyError, OSError, TimeoutError):
            if attempt:
                raise Rejected(500, "accounting_unconfirmed") from None


async def complete(
    factory: registry.Factory,
    client: httpx.AsyncClient,
    settings: Settings,
    req: ChatRequest,
    key: str,
    rid: str,
) -> ChatResponse:
    start = time.monotonic()
    try:
        model = await begin(factory, key, req, rid)
    except (SQLAlchemyError, OSError, TimeoutError):
        raise Rejected(503, "database_unavailable") from None
    dispatch = time.monotonic()
    result = None
    error = None
    try:
        async with asyncio.timeout(90):
            result = await providers.generate(
                model.provider, model.native, req, client, settings
            )
        if not valid_output(req, result.content):
            error = Rejected(502, "output_schema_mismatch")
    except providers.ProviderFailure as exc:
        error = Rejected(exc.status, exc.code)
    except TimeoutError:
        error = Rejected(504, "provider_timeout")
    now = time.monotonic()
    i = result.input_tokens if result else None
    o = result.output_tokens if result else None
    await finalize(
        factory,
        {
            "status": error.status if error else 200,
            "reason": error.code if error else "manual",
            "id": rid,
            "i": i,
            "o": o,
            "provider_ms": (now - dispatch) * 1000,
            "total_ms": (now - start) * 1000,
        },
    )
    if error:
        raise error
    assert result
    return ChatResponse.model_validate(
        {
            "id": "chatcmpl-" + rid,
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model.id,
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": result.content},
                    "finish_reason": result.finish,
                }
            ],
            "usage": None
            if i is None and o is None
            else {
                "prompt_tokens": i,
                "completion_tokens": o,
                "total_tokens": i + o if i is not None and o is not None else None,
            },
            "gateway": {
                "request_id": rid,
                "provider": model.provider,
                "latency_ms": (time.monotonic() - start) * 1000,
            },
        }
    )
