"""Versioned USD per million tokens. Unknown amounts remain unknown."""

from datetime import datetime
from decimal import Decimal, localcontext
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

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


async def financial_access(s: AsyncSession, key: str) -> bool:
    return bool(
        await s.scalar(
            text("""SELECT a.workspace_id IS NULL OR EXISTS(
        SELECT FROM config.memberships m WHERE m.account_id=k.issued_by AND m.workspace_id=a.workspace_id
        AND m.role IN ('owner','admin')) FROM config.api_keys k JOIN config.applications a ON a.id=k.application_id
        WHERE k.key_hash=:h"""),
            {"h": registry.digest(key)},
        )
    )


def redact_costs(rows: list[dict[str, Any]]) -> None:
    for row in rows:
        for name in (
            "estimated_usd",
            "known_usd",
            "pricing_version",
            "pricing_versions",
            "unknown_costs",
        ):
            if name in row:
                row[name] = None
        if "attempts" in row and isinstance(row["attempts"], list):
            redact_costs(row["attempts"])


async def explore(
    factory: registry.Factory,
    key: str,
    limit: int = 20,
    cursor: str | None = None,
    *,
    status: int | None = None,
    model: str | None = None,
    provider: str | None = None,
) -> dict[str, Any]:
    if not 1 <= limit <= 100:
        raise ValueError("Invalid page size")
    async with factory.begin() as s:
        grant = await registry.report_grant(s, key, "requests")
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
        if status is not None:
            if not 100 <= status <= 599:
                raise ValueError("Invalid status")
            params["status"] = status
            boundary += " AND status=:status"
        if model is not None:
            params["model"] = model
            boundary += " AND model_id=:model"
        if provider is not None:
            params["provider"] = provider
            boundary += " AND split_part(model_id,'/',1)=:provider"
        result = await s.execute(
            text(
                """SELECT id,(SELECT run_id FROM evaluation.results WHERE request_id=operational.requests.id) evaluation_run_id,created_at,requested_model,model_id,policy,strategy,reason,status,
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
        if not await financial_access(s, key):
            redact_costs(items)
        return {"items": items, "next_cursor": next_cursor}


async def summary(
    factory: registry.Factory, key: str, period: str = "day"
) -> list[dict[str, Any]]:
    if period not in {"day", "month"}:
        raise ValueError("Invalid period")
    async with factory.begin() as s:
        grant = await registry.report_grant(s, key, "usage")
        result = await s.execute(
            text("""WITH model_days AS (
          SELECT bucket,model_id,attempts,requests,failed_attempts,pending_attempts,
          known_input_tokens,known_output_tokens,unknown_costs,known_usd,latency_sum_ms,latency_count,
          median_ms,p95_ms,p99_ms,false AS archived
          FROM operational.detail_models v WHERE application_id=:app AND NOT EXISTS
          (SELECT 1 FROM operational.daily d WHERE d.application_id=:app AND d.bucket=v.bucket AND d.sealed)
          UNION ALL
          SELECT d.bucket,m.*,true FROM operational.daily d CROSS JOIN LATERAL
          jsonb_to_recordset(d.totals->'models') AS m(model_id text,attempts bigint,requests bigint,
          failed_attempts bigint,pending_attempts bigint,known_input_tokens numeric,known_output_tokens numeric,
          unknown_costs bigint,known_usd numeric,latency_sum_ms numeric,latency_count bigint,
          median_ms float8,p95_ms float8,p99_ms float8)
          WHERE d.application_id=:app AND d.sealed
        ), grouped AS (
          SELECT date_trunc(:period,bucket::timestamp)::date AS bucket,model_id,
          sum(attempts)::bigint AS attempts,sum(requests)::bigint AS requests,
          sum(failed_attempts)::bigint AS failed_attempts,sum(pending_attempts)::bigint AS pending_attempts,
          sum(known_input_tokens)::text AS known_input_tokens,sum(known_output_tokens)::text AS known_output_tokens,
          sum(unknown_costs)::bigint AS unknown_costs,sum(known_usd)::text AS known_usd,
          CASE WHEN sum(unknown_costs)=0 THEN sum(known_usd)::text END AS estimated_usd,
          (sum(latency_sum_ms)/nullif(sum(latency_count),0))::float8 AS mean_ms,
          count(*) AS days,bool_or(archived) AS archived,
          max(median_ms) AS median,max(p95_ms) AS p95,max(p99_ms) AS p99
          FROM model_days GROUP BY 1,2)
          SELECT bucket,model_id,attempts,requests,failed_attempts,pending_attempts,known_input_tokens,
          known_output_tokens,unknown_costs,known_usd,estimated_usd,mean_ms,
          CASE WHEN days=1 THEN median ELSE q.p[1] END AS median_ms,
          CASE WHEN days=1 THEN p95 ELSE q.p[2] END AS p95_ms,
          CASE WHEN days=1 THEN p99 ELSE q.p[3] END AS p99_ms
          FROM grouped g LEFT JOIN LATERAL (
            SELECT percentile_cont(ARRAY[0.5,0.95,0.99]) WITHIN GROUP(ORDER BY a.latency_ms) AS p
            FROM operational.requests r JOIN operational.request_attempts a ON a.request_id=r.id
            WHERE g.days>1 AND NOT g.archived AND r.application_id=:app AND a.model_id=g.model_id
            AND date_trunc(:period,r.created_at AT TIME ZONE 'UTC')::date=g.bucket
          ) q ON true ORDER BY 1 DESC,2"""),
            {"app": grant.app, "period": period},
        )
        data = [dict(row) for row in result.mappings()]
        if not await financial_access(s, key):
            redact_costs(data)
        return data


async def daily(factory: registry.Factory, key: str) -> list[dict[str, Any]]:
    async with factory.begin() as s:
        grant = await registry.report_grant(s, key, "usage")
        rows = await s.execute(
            text("""SELECT bucket,totals-'models' AS data FROM operational.daily
            WHERE application_id=:app AND sealed
            UNION ALL SELECT bucket,totals-'models' FROM operational.day_snapshots v
            WHERE application_id=:app AND NOT EXISTS (SELECT 1 FROM operational.daily d
            WHERE d.application_id=:app AND d.bucket=v.bucket AND d.sealed) ORDER BY 1 DESC"""),
            {"app": grant.app},
        )
        data = [{"bucket": r.bucket, **r.data} for r in rows]
        if not await financial_access(s, key):
            redact_costs(data)
        return data
