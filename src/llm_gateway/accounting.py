"""Versioned USD per million tokens. Unknown amounts remain unknown."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any

from sqlalchemy import text

from . import registry


def estimate(
    input_tokens: int | None,
    output_tokens: int | None,
    input_rate: Decimal | None,
    output_rate: Decimal | None,
) -> Decimal | None:
    if (
        input_tokens is None
        or output_tokens is None
        or input_rate is None
        or output_rate is None
    ):
        return None
    with localcontext() as ctx:
        ctx.prec = 50
        return (
            (input_tokens * input_rate + output_tokens * output_rate) / 1000000
        ).quantize(Decimal("1e-12"))


async def price(
    factory: registry.Factory, model_id: str, input_rate: Decimal, output_rate: Decimal
) -> int:
    for rate in (input_rate, output_rate):
        if (
            not rate.is_finite()
            or not 0 <= rate < 10**12
            or rate != rate.quantize(Decimal("0.000001"))
        ):
            raise ValueError(
                "Expected a nonnegative rate with up to six fractional digits"
            )
    async with factory.begin() as s:
        version = await s.scalar(
            text("""INSERT INTO config.pricing(model_id,input_rate,output_rate)
        VALUES (:m,:i,:o) RETURNING version"""),
            {"m": model_id, "i": input_rate, "o": output_rate},
        )
        return int(version)


async def explore(
    factory: registry.Factory, key: str, limit: int = 20, cursor: str | None = None
) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise ValueError("Invalid page size")
    async with factory.begin() as s:
        grant = await registry.authenticate(s, key)
        if not grant:
            raise PermissionError
        params: dict[str, Any] = {"app": grant.app, "n": limit + 1}
        boundary = ""
        if cursor is not None:
            stamp, _, identifier = cursor.partition("|")
            ts = datetime.fromisoformat(stamp)
            if (
                ts.tzinfo is None
                or len(identifier) != 32
                or not all(v in "0123456789abcdef" for v in identifier)
            ):
                raise ValueError("Bad cursor")
            params.update(ts=ts, rid=identifier)
            boundary = " AND (created_at,id)<(:ts,:rid)"
        result = await s.execute(
            text(
                """SELECT id,created_at,requested_model,model_id,policy,strategy,reason,status,
            latency_ms,input_tokens,output_tokens,blocked,finished_at FROM operational.requests
            WHERE application_id=:app"""
                + boundary
                + " ORDER BY created_at DESC,id DESC LIMIT :n"
            ),
            params,
        )
        rows = [dict(row) for row in result.mappings()]
        items = rows[:limit]
        index = {r["id"]: r for r in items}
        for r in items:
            r["attempts"] = []
        if items:
            attempts = await s.execute(
                text("""SELECT request_id,attempt_number,created_at,model_id,status,reason,
                latency_ms,input_tokens,output_tokens,pricing_version,estimated_usd,finished_at
                FROM operational.request_attempts WHERE request_id=ANY(CAST(:ids AS text[]))
                ORDER BY request_id,attempt_number"""),
                {"ids": list(index)},
            )
            for a in attempts.mappings():
                index[a["request_id"]]["attempts"].append(dict(a))
        for r in items:
            costs = [a["estimated_usd"] for a in r["attempts"]]
            r["estimated_usd"] = (
                sum(costs) if costs and None not in costs and r["finished_at"] else None
            )
            for attempt in r["attempts"]:
                if attempt["estimated_usd"] is not None:
                    attempt["estimated_usd"] = str(attempt["estimated_usd"])
            if r["estimated_usd"] is not None:
                r["estimated_usd"] = str(r["estimated_usd"])
        next_cursor = None
        if len(rows) > limit:
            next_cursor = items[-1]["created_at"].isoformat() + "|" + items[-1]["id"]
        return {"items": items, "next_cursor": next_cursor}


async def summary(
    factory: registry.Factory, key: str, period: str = "day"
) -> list[dict[str, Any]]:
    if period not in {"day", "month"}:
        raise ValueError("Invalid period")
    async with factory.begin() as s:
        grant = await registry.authenticate(s, key)
        if not grant:
            raise PermissionError
        result = await s.execute(
            text("""SELECT date_trunc(:period,a.created_at AT TIME ZONE 'UTC')::date AS bucket,
            a.model_id,count(*) AS attempts,count(distinct a.request_id) AS requests,
            count(*) FILTER(WHERE a.status>=400) AS failed_attempts,
            count(*) FILTER(WHERE a.finished_at IS NULL) AS pending_attempts,
            sum(a.input_tokens)::text AS known_input_tokens,sum(a.output_tokens)::text AS known_output_tokens,
            count(*)-count(a.estimated_usd) AS unknown_costs,
            sum(a.estimated_usd)::text AS known_usd,
            CASE WHEN count(*)=count(a.estimated_usd) THEN sum(a.estimated_usd)::text END AS estimated_usd,
            avg(a.latency_ms) AS mean_ms,percentile_cont(0.5) WITHIN GROUP(ORDER BY a.latency_ms) AS median_ms,
            percentile_cont(0.95) WITHIN GROUP(ORDER BY a.latency_ms) AS p95_ms,
            percentile_cont(0.99) WITHIN GROUP(ORDER BY a.latency_ms) AS p99_ms
            FROM operational.requests r JOIN operational.request_attempts a ON a.request_id=r.id
            WHERE r.application_id=:app GROUP BY 1,2 ORDER BY 1 DESC,2"""),
            {"app": grant.app, "period": period},
        )
        return [dict(row) for row in result.mappings()]
