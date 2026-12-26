"""Service-owned transaction boundaries for a policy-controlled inference."""

import asyncio
import json
import math
import time
from decimal import Decimal
from typing import Any

import httpx
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from . import accounting, budgets, credentials, providers, registry, traffic
from .config import Settings
from .contracts import ChatRequest, ChatResponse, JsonOutput, StringProperty
from .hub import Link
from .reliability import Circuit, delay
from .routing import (
    Rejected,
    check,
    effective_policy,
    fallback_enabled,
    plan,
    token_budget,
)
from .telemetry import Telemetry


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
    factory: registry.Factory,
    key: str,
    req: ChatRequest,
    rid: str,
) -> tuple[list[registry.Model], registry.Grant]:
    async with factory.begin() as s:
        grant = await registry.authenticate(s, key)
        if not grant:
            raise Rejected(401, "invalid_key")
        if "inference" not in grant.scopes:
            raise Rejected(403, "insufficient_scope")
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
                if values.get("reservation"):
                    await budgets.settle(s, values["reservation"], values["charge"])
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
                    extra = (
                        ",model_id=:selected"
                        if table == "requests"
                        else ",estimated_usd=:cost"
                    )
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
    circuits: dict[str, Circuit],
    telemetry: Telemetry,
    links: dict[str, Link] | None = None,
    redis: Redis | None = None,
) -> ChatResponse:
    lease = traffic.Lease(redis)
    try:
        return await dispatch(
            factory, client, settings, req, key, rid, circuits, telemetry, links, lease
        )
    finally:
        await lease.release()


async def dispatch(
    factory: registry.Factory,
    client: httpx.AsyncClient,
    settings: Settings,
    req: ChatRequest,
    key: str,
    rid: str,
    circuits: dict[str, Circuit],
    telemetry: Telemetry,
    links: dict[str, Link] | None,
    lease: traffic.Lease,
) -> ChatResponse:
    start = time.monotonic()
    try:
        routes, grant = await begin(factory, key, req, rid)
    except (SQLAlchemyError, OSError, TimeoutError):
        raise Rejected(503, "database_unavailable") from None
    deadline = start + settings.request_timeout
    queue = [(m, 0) for m in routes]
    number = 0
    while queue:
        model, retries = queue.pop(0)
        link = links.get(model.device_id) if links and model.device_id else None
        circuit = (
            (link.circuit if link else Circuit(provider="ollama"))
            if model.device_id
            else circuits[model.provider]
        )
        generation = circuit.generation
        acquired = False
        try:
            async with factory.begin() as session:
                current = await registry.authenticate(session, key)
                fresh = await registry.resolve(session, key, model.id)
                denial = None
                if current != grant or fresh != model or check(req, grant, fresh):
                    denial = "revalidation_failed"
                elif time.monotonic() >= deadline:
                    denial = "deadline_exceeded"
                admission_error = None
                attempt_settings = settings
                if not denial and model.provider == "gemini":
                    attempt_settings, circuit = await credentials.for_attempt(
                        session, grant.app, settings, circuit
                    )
                if not denial and not circuit.acquire(time.monotonic()):
                    denial = "circuit_open"
                reservation = None
                if not denial:
                    acquired = True
                    generation = circuit.generation
                    rates = (
                        await session.execute(
                            text(
                                """SELECT version,input_rate,output_rate FROM config.pricing WHERE model_id=:m ORDER BY version DESC LIMIT 1"""
                            ),
                            {"m": model.id},
                        )
                    ).first()
                    try:
                        async with session.begin_nested():
                            # Roll back quota and every hold if any admission check fails.
                            if not number:
                                if not await registry.reserve_request(session, key):
                                    raise Rejected(429, "key_quota_exhausted")
                                if not await registry.touch(session, key):
                                    raise Rejected(401, "invalid_key")
                            reservation = await budgets.reserve(
                                session, key, req, model, rates, rid, number + 1
                            )
                            tokens = (
                                token_budget(req, 1)
                                if req.max_tokens
                                else (
                                    model.context_limit
                                    if number
                                    else max(m.context_limit for m in routes)
                                )
                            )
                            await lease.acquire(
                                await traffic.rules(session, key), tokens
                            )
                    except Rejected as exc:
                        # No provider probe was dispatched.
                        if circuit.generation == generation:
                            circuit.probing = False
                        admission_error = exc
                        denial = exc.code
                if denial:
                    skip = denial == "circuit_open" and bool(queue)
                    failure = (
                        denial
                        if denial != "revalidation_failed" and not fallback_enabled(req)
                        else "no_permitted_fallback"
                    )
                    status = 504 if failure == "deadline_exceeded" else 503
                    if admission_error:
                        failure, status = admission_error.code, admission_error.status
                    await session.execute(
                        text("""UPDATE operational.requests SET
                    blocked=array_append(blocked,:denial),status=:status,reason=:reason,
                    finished_at=CASE WHEN :done THEN now() END,latency_ms=:elapsed WHERE id=:id"""),
                        {
                            "id": rid,
                            "denial": model.id + "=" + denial,
                            "status": None if skip else status,
                            "reason": failure,
                            "done": not skip,
                            "elapsed": (time.monotonic() - start) * 1000,
                        },
                    )
                else:
                    number += 1
                    await session.execute(
                        text("""INSERT INTO operational.request_attempts
                    (request_id,attempt_number,model_id,pricing_version,device_id) VALUES (:id,:number,:model,:version,:device)"""),
                        {
                            "id": rid,
                            "number": number,
                            "model": model.id,
                            "device": model.device_id,
                            "version": rates.version if rates else None,
                        },
                    )
            if denial:
                if skip:
                    continue
                raise Rejected(status, failure)
        except (SQLAlchemyError, OSError, TimeoutError, asyncio.CancelledError) as exc:
            if acquired and circuit.probing and generation == circuit.generation:
                circuit.failure(time.monotonic())
            if isinstance(exc, asyncio.CancelledError):
                raise
            raise Rejected(503, "database_unavailable") from None
        dispatch = time.monotonic()
        result = None
        error = None
        guidance = 0.0
        try:
            remaining = deadline - dispatch
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(min(remaining, settings.attempt_timeout)):
                if model.device_id:
                    if not link or not model.device_model:
                        raise providers.ProviderFailure("device_unavailable", 503)

                    async def recheck(model: registry.Model = model) -> None:
                        try:
                            async with factory.begin() as s:
                                if (
                                    await registry.authenticate(s, key) != grant
                                    or await registry.resolve(s, key, model.id) != model
                                ):
                                    raise providers.ProviderFailure(
                                        "revalidation_failed", 403
                                    )
                        except (SQLAlchemyError, OSError):
                            raise providers.ProviderFailure(
                                "database_unavailable", 503
                            ) from None

                    result = await link.run(model.device_model, req, recheck)
                else:
                    result = await providers.generate(
                        model.provider, model.native, req, client, attempt_settings
                    )
            if not valid_output(req, result.content):
                error = Rejected(502, "output_schema_mismatch")
        except providers.ProviderFailure as exc:
            error = Rejected(exc.status, exc.code)
            guidance = exc.guidance
        except TimeoutError:
            error = Rejected(
                504, "device_timeout" if model.device_id else "provider_timeout"
            )
        except (asyncio.CancelledError, Exception):
            if circuit.probing and generation == circuit.generation:
                circuit.failure(time.monotonic())
            raise
        now = time.monotonic()
        i = result.input_tokens if result else None
        o = result.output_tokens if result else None
        transient = bool(
            error
            and error.code
            in {
                "device_unavailable",
                "provider_timeout",
                "provider_unavailable",
                "provider_rate_limited",
            }
        )
        if generation == circuit.generation:
            if transient:
                circuit.failure(now, guidance)
            elif not error or circuit.probing:
                circuit.success()
        pause = delay(retries, guidance)
        again = (
            transient
            and not model.device_id
            and retries < settings.max_retries
            and now + pause < deadline
            and circuit.failures < circuit.threshold
        )
        if again:
            queue.insert(0, (model, retries + 1))
        continuing = transient and bool(queue) and now < deadline
        exhausted = transient and fallback_enabled(req) and not continuing
        reason = (
            "retry"
            if retries
            else "fallback"
            if model != routes[0]
            else "ordered"
            if req.model == "auto"
            else "manual"
        )
        cost = (
            accounting.estimate(i, o, rates.input_rate, rates.output_rate)
            if rates
            else None
        )
        telemetry.record(
            model.provider,
            reason,
            error.code if error else "success",
            now - dispatch,
            i,
            o,
            cost,
        )
        await finalize(
            factory,
            {
                "number": number,
                "selected": model.id,
                "cost": cost,
                "reservation": reservation,
                "charge": Decimal(0)
                if remaining <= 0
                or (
                    error
                    and error.code
                    in {"provider_credentials", "unsupported_message_order"}
                )
                else cost,
                "continuing": continuing,
                "exhausted": exhausted,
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
            if again:
                await asyncio.sleep(max(0, min(deadline - time.monotonic(), pause)))
            continue
        if exhausted:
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
