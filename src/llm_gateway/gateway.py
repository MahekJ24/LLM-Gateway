"""Service-owned transaction boundaries for a policy-controlled inference."""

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
from .routing import (
    Rejected,
    check,
    effective_policy,
    fallback_enabled,
    plan,
)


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
) -> tuple[list[registry.Model], registry.Grant]:
    async with factory.begin() as s:
        grant = await registry.authenticate(s, key)
        if not grant:
            raise Rejected(401, "invalid_key")
        auto = req.model == "auto"
        primary = None if auto else await registry.resolve(s, key, req.model)
        models = await registry.ordered(s, key) if auto or fallback_enabled(req) else []
        if not auto:
            models = (
                ([primary] + [m for m in models if m != primary]) if primary else []
            )
        routes = plan(req, grant, models, cross_provider=grant.cross_provider)
        model = routes[0] if routes else primary
        error = check(req, grant, model)
        if auto and not grant.automatic:
            error = Rejected(400, "automatic_routing_unavailable")
            model = None
        elif auto and not routes:
            error = Rejected(403, "no_eligible_model")
        blocked = []
        if fallback_enabled(req):
            for candidate in models:
                if candidate not in routes:
                    denial = check(req, grant, candidate)
                    blocked.append(
                        candidate.id
                        + "="
                        + (denial.code if denial else "transition_denied")
                    )
        await s.execute(
            text("""INSERT INTO operational.requests
            (id, application_id, requested_model, model_id, policy, reason,status,finished_at,strategy,blocked)
            VALUES (:id,:app,:requested,:model,:policy,:reason,:status,
             CASE WHEN :blocked THEN now() END,:strategy,:denials)"""),
            {
                "id": rid,
                "app": grant.app,
                "strategy": "ordered" if auto else "manual",
                "denials": blocked,
                "requested": req.model if model else "unresolved",
                "model": model.id if model else None,
                "policy": effective_policy(req, grant),
                "reason": error.code if error else ("ordered" if auto else "manual"),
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
    return routes, grant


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
                        "request_id=:id AND attempt_number=:number",
                        values["provider_ms"],
                    ),
                    ("requests", "id=:id", values["total_ms"]),
                ]:
                    if table == "requests" and values["continuing"]:
                        continue
                    extra = ",model_id=:selected" if table == "requests" else ""
                    params = {**values, "latency": latency}
                    if table == "requests" and values["exhausted"]:
                        params.update(status=503, reason="no_permitted_fallback")
                    query = f"UPDATE operational.{table} {assignments}{extra} WHERE {predicate} RETURNING true"
                    if not await s.scalar(text(query), params):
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
        routes, grant = await begin(factory, key, req, rid)
    except (SQLAlchemyError, OSError, TimeoutError):
        raise Rejected(503, "database_unavailable") from None
    deadline = start + 90
    for number, model in enumerate(routes, 1):
        if number > 1:
            try:
                async with factory.begin() as session:
                    current = await registry.authenticate(session, key)
                    fresh = await registry.resolve(session, key, model.id)
                    if (
                        current != grant
                        or fresh != model
                        or check(req, grant, fresh)
                        or time.monotonic() >= deadline
                    ):
                        await session.execute(
                            text("""UPDATE operational.requests SET status=503,
                        reason='no_permitted_fallback',finished_at=now(),
                        blocked=array_append(blocked,:denial) WHERE id=:id"""),
                            {"id": rid, "denial": model.id + "=revalidation_failed"},
                        )
                        denied = True
                    else:
                        await session.execute(
                            text("""INSERT INTO operational.request_attempts
                        (request_id,attempt_number,model_id) VALUES (:id,:number,:model)"""),
                            {"id": rid, "number": number, "model": model.id},
                        )
                        denied = False
                if denied:
                    raise Rejected(503, "no_permitted_fallback")
            except (SQLAlchemyError, OSError, TimeoutError):
                raise Rejected(503, "database_unavailable") from None
        dispatch = time.monotonic()
        result = None
        error = None
        try:
            remaining = deadline - dispatch
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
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
        retry = bool(
            error
            and error.code
            in {"provider_timeout", "provider_unavailable", "provider_rate_limited"}
            and fallback_enabled(req)
        )
        continuing = retry and number < len(routes) and now < deadline
        reason = (
            "fallback" if number > 1 else "ordered" if req.model == "auto" else "manual"
        )
        await finalize(
            factory,
            {
                "number": number,
                "selected": model.id,
                "continuing": continuing,
                "exhausted": retry and not continuing,
                "status": error.status if error else 200,
                "reason": error.code if error else reason,
                "id": rid,
                "i": i,
                "o": o,
                "provider_ms": (now - dispatch) * 1000,
                "total_ms": (now - start) * 1000,
            },
        )
        if continuing:
            continue
        if retry:
            raise Rejected(503, "no_permitted_fallback")
        if error:
            raise error
        break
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
