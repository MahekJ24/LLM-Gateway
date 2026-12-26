"""Application-scoped snapshots, detached benchmark execution and historical reports."""

import asyncio
import json
import math
import time
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.datastructures import State

from . import gates, registry
from .contracts import Wire
from .gateway import complete, unique_object
from .management import issue
from .routing import Rejected, check
from .scoring import Dataset, score
from .tenancy import authorize

router = APIRouter(prefix="/manage/apps/{aid}", tags=["Evaluation"])


class Lines(Wire):
    jsonl: str = Field(max_length=1048576)


class Run(Wire):
    dataset_id: str
    models: list[str] = Field(min_length=1, max_length=6)
    confirm_hosted: bool = False


def decode(lines: str) -> Dataset:
    try:
        items = [
            json.loads(line, object_pairs_hook=unique_object)
            for line in lines.split("\n")
            if line.strip()
        ]
        if not items or not isinstance(items[0], dict) or "cases" in items[0]:
            raise ValueError
        return Dataset.model_validate({**items[0], "cases": items[1:]})
    except (ValueError, RecursionError):
        raise HTTPException(400) from None


@router.post("/datasets")
async def save_dataset(
    request: Request, aid: str, body: Dataset | Lines
) -> dict[str, Any]:
    dataset = decode(body.jsonl) if isinstance(body, Lines) else body
    raw = dataset.model_dump_json(by_alias=True, exclude_none=True)
    if len(raw.encode()) > 1048576 or r"\u0000" in raw:
        raise HTTPException(400)
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
        args = {"id": uuid4().hex, "app": aid, "name": dataset.name, "data": raw}
        version = await s.scalar(
            text("""INSERT INTO evaluation.datasets(id,application_id,name,version,body)
        SELECT :id,:app,:name,coalesce(max(version),0)+1,CAST(:data AS jsonb) FROM evaluation.datasets
        WHERE name=:name AND application_id=:app RETURNING version"""),
            args,
        )
    return {"id": args["id"], "version": version}


@router.get("/datasets")
async def datasets(request: Request, aid: str) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
        rows = await s.execute(
            text("""SELECT id,name,version,created_at,jsonb_array_length(body->'cases') AS total,
        body->'allowed_providers' AS allowed_providers FROM evaluation.datasets WHERE application_id=:app ORDER BY created_at DESC"""),
            {"app": aid},
        )
        return [dict(row) for row in rows.mappings()]


async def load(s: AsyncSession, aid: str, did: str) -> Dataset:
    body = await s.scalar(
        text(
            "SELECT body FROM evaluation.datasets WHERE id=:id AND application_id=:app"
        ),
        {"id": did, "app": aid},
    )
    if not body:
        raise HTTPException(404)
    return Dataset.model_validate(body)


@router.get("/datasets/{did}/export")
async def export(
    request: Request, aid: str, did: str, format: Literal["json", "jsonl"] = "json"
) -> Response:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
        data = await load(s, aid, did)
    raw = data.model_dump_json(by_alias=True, exclude_none=True)
    if format == "jsonl":
        header = data.model_dump_json(exclude={"cases"})
        raw = (
            "\n".join(
                [
                    header,
                    *[
                        c.model_dump_json(by_alias=True, exclude_none=True)
                        for c in data.cases
                    ],
                ]
            )
            + "\n"
        )
    return Response(
        raw,
        media_type="application/json" if format == "json" else "application/x-ndjson",
        headers={
            "Content-Disposition": f'attachment; filename="dataset-{did}.{format}"'
        },
    )


async def discard(factory: registry.Factory, key: str) -> None:
    async with factory.begin() as s:
        for table in ("api_key_permissions", "api_keys"):
            await s.execute(
                text("DELETE FROM config." + table + " WHERE key_hash=:h"),
                {"h": registry.digest(key)},
            )


async def execute(
    state: State, key: str, run: str, data: Dataset, models: list[str]
) -> None:
    status = "failed"
    try:
        async with asyncio.timeout(300):
            for case in data.cases:
                for model in models:
                    rid = uuid4().hex
                    start = time.perf_counter()
                    error = None
                    value = None
                    try:
                        response = await complete(
                            state.sessions,
                            state.client,
                            state.settings,
                            data.chat(case, model),
                            key,
                            rid,
                            state.circuits,
                            state.telemetry,
                            state.links,
                            state.redis,
                        )
                        value = score(case, response.choices[0].message.content)
                    except Rejected as exc:
                        error = exc.code
                    elapsed = (time.perf_counter() - start) * 1000
                    async with state.sessions.begin() as s:
                        await s.execute(
                            text("""INSERT INTO evaluation.results(run_id,model_id,case_id,request_id,evaluator,score,passed,error,elapsed_ms,threshold,input_tokens,output_tokens,estimated_usd)
                        SELECT :run,:model,:cid,:rid,:kind,:value,:ok,:error,:ms,:threshold,
                        CASE WHEN count(*)=count(input_tokens) THEN sum(input_tokens) END,
                        CASE WHEN count(*)=count(output_tokens) THEN sum(output_tokens) END,
                        CASE WHEN count(*)=count(estimated_usd) THEN sum(estimated_usd) END
                        FROM operational.request_attempts WHERE request_id=:rid"""),
                            {
                                "run": run,
                                "model": model,
                                "cid": case.id,
                                "rid": rid,
                                "kind": case.evaluator,
                                "value": value,
                                "ok": value is not None and value >= case.threshold,
                                "error": error,
                                "ms": elapsed,
                                "threshold": case.threshold,
                            },
                        )
            status = "completed"
    except TimeoutError:
        status = "expired"
    except Exception:  # noqa: BLE001 - never serialize provider errors or dataset content
        status = "failed"
    finally:
        await discard(state.sessions, key)
        async with state.sessions.begin() as s:
            await s.execute(
                text(
                    "UPDATE evaluation.runs SET status=:status,finished_at=now() WHERE id=:id"
                ),
                {"status": status, "id": run},
            )
            await finalize_gate(s, run)


@router.post("/runs")
async def start(
    request: Request, aid: str, body: Run, tasks: BackgroundTasks
) -> dict[str, str]:
    if "auto" in body.models or len(set(body.models)) != len(body.models):
        raise HTTPException(400)
    state = request.app.state
    key = (await issue(request, aid, "Evaluation", True))["key"]
    run = uuid4().hex
    try:
        async with state.sessions.begin() as s:
            await authorize(s, request, aid)
            data = await load(s, aid, body.dataset_id)
            grant = await registry.authenticate(s, key)
            if not grant:
                raise HTTPException(403)
            for mid in body.models:
                model = await registry.resolve(s, key, mid)
                if (
                    not model
                    or model.id != mid
                    or (model.provider == "gemini" and not body.confirm_hosted)
                ):
                    raise HTTPException(403)
                for case in data.cases:
                    if check(data.chat(case, mid), grant, model):
                        raise HTTPException(403)
            if await s.scalar(
                text("""SELECT true FROM evaluation.runs r JOIN evaluation.datasets d ON d.id=r.dataset_id
            WHERE d.application_id=:app AND r.status='running' AND r.created_at>now()-interval '6 minutes'"""),
                {"app": aid},
            ):
                raise HTTPException(409)
            await s.execute(
                text(
                    """INSERT INTO evaluation.runs(id,dataset_id,models,status,baseline_id,gate_policy)
                    SELECT :id,d.id,:models,'running',b.run_id,b.policy FROM evaluation.datasets d
                    LEFT JOIN evaluation.baselines b ON b.dataset_id=d.id AND b.models=:canonical
                    WHERE d.id=:dataset"""
                ),
                {
                    "id": run,
                    "dataset": body.dataset_id,
                    "models": body.models,
                    "canonical": sorted(body.models),
                },
            )
        tasks.add_task(execute, state, key, run, data, body.models)
    except BaseException:
        await discard(state.sessions, key)
        raise
    return {"id": run}


HISTORY = """SELECT r.id,r.gate,r.baseline_id,d.id dataset_id,d.name,d.version,r.models,r.created_at,r.finished_at,
jsonb_array_length(d.body->'cases') AS total,
CASE WHEN r.status='running' AND r.created_at<now()-interval '6 minutes' THEN 'expired' ELSE r.status END status
FROM evaluation.runs r JOIN evaluation.datasets d ON r.dataset_id=d.id WHERE d.application_id=:app"""


@router.get("/runs")
async def history(request: Request, aid: str) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
        rows = await s.execute(
            text(HISTORY + " ORDER BY r.created_at DESC LIMIT 100"), {"app": aid}
        )
        return [dict(row) for row in rows.mappings()]


def summarize(model: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    rows = [item for item in items if item["model_id"] == model]
    times = sorted(r["elapsed_ms"] for r in rows)
    n = len(rows)
    ok = sum(r["passed"] for r in rows)
    errors = sum(r["error"] is not None for r in rows)

    def total(k: str) -> Any:
        return (
            sum(r[k] for r in rows)
            if n and all(r[k] is not None for r in rows)
            else None
        )

    def validity(kind: str) -> float | None:
        checks = [r["passed"] for r in rows if r["evaluator"] == kind]
        return sum(checks) / len(checks) if checks else None

    return {
        "model": model,
        "total": n,
        "passed": ok,
        "failed": n - ok,
        "quality_failures": n - ok - errors,
        "errors": errors,
        "pass_rate": ok / n if n else None,
        "completion_rate": (n - errors) / n if n else None,
        "error_rate": errors / n if n else None,
        "mean_ms": sum(times) / n if n else None,
        "p95_ms": times[math.ceil(0.95 * n) - 1] if n else None,
        "requests_per_second": 1000 * n / sum(times) if sum(times) else None,
        "input_tokens": total("input_tokens"),
        "output_tokens": total("output_tokens"),
        "estimated_usd": total("estimated_usd"),
        "json_validity": validity("json"),
        "schema_validity": validity("schema"),
        "weaknesses": sorted(
            {r["evaluator"] for r in rows if not r["passed"] and not r["error"]}
        ),
    }


@router.get("/runs/{run}")
async def report(request: Request, aid: str, run: str) -> dict[str, Any]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
        row = await evidence(s, aid, run)
        items = row["results"]
        if request.state.actor.role == "developer":
            for item in items:
                item["estimated_usd"] = None
    return {
        **row,
        "results": items,
        "comparison": [summarize(m, items) for m in row["models"]],
    }


class Pin(Wire):
    baseline_id: str
    policy: gates.Policy


async def evidence(s: AsyncSession, aid: str, run: str) -> dict[str, Any]:
    row = (
        (await s.execute(text(HISTORY + " AND r.id=:run"), {"app": aid, "run": run}))
        .mappings()
        .first()
    )
    if not row:
        raise HTTPException(404)
    rows = await s.execute(
        text(
            "SELECT * FROM evaluation.results WHERE run_id=:run ORDER BY model_id,case_id"
        ),
        {"run": run},
    )
    return {**row, "results": [dict(r) for r in rows.mappings()]}


@router.put("/baseline")
async def pin(request: Request, aid: str, body: Pin) -> dict[str, Any]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid, minimum="admin")
        raw = await evidence(s, aid, body.baseline_id)
        try:
            baseline = gates.validated(raw)
        except ValueError:
            raise HTTPException(400) from None
        await s.execute(
            text("""INSERT INTO evaluation.baselines(dataset_id,models,run_id,policy)
        VALUES(:did,:models,:run,CAST(:policy AS jsonb)) ON CONFLICT(dataset_id,models)
        DO UPDATE SET run_id=excluded.run_id,policy=excluded.policy"""),
            {
                "did": baseline.dataset_id,
                "models": sorted(baseline.models),
                "run": baseline.id,
                "policy": body.policy.model_dump_json(),
            },
        )
    return body.model_dump()


@router.get("/baselines")
async def baselines(request: Request, aid: str) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
        rows = await s.execute(
            text("""SELECT b.dataset_id,b.run_id,b.models,b.policy FROM evaluation.baselines b
        JOIN evaluation.datasets d ON d.id=b.dataset_id WHERE d.application_id=:aid"""),
            {"aid": aid},
        )
        return [dict(r) for r in rows.mappings()]


async def finalize_gate(s: AsyncSession, run: str) -> None:
    row = (
        await s.execute(
            text("""SELECT d.application_id,r.baseline_id,r.gate_policy FROM evaluation.runs r
    JOIN evaluation.datasets d ON d.id=r.dataset_id WHERE r.id=:id AND r.baseline_id IS NOT NULL"""),
            {"id": run},
        )
    ).first()
    if not row:
        return
    try:
        verdict = gates.evaluate(
            await evidence(s, row.application_id, row.baseline_id),
            await evidence(s, row.application_id, run),
            gates.Policy.model_validate(row.gate_policy),
        )
    except (ValueError, HTTPException):
        verdict = {
            "passed": False,
            "error": "incomplete_or_incompatible",
            "baseline_id": row.baseline_id,
            "candidate_id": run,
            "policy": row.gate_policy,
        }
    await s.execute(
        text("UPDATE evaluation.runs SET gate=CAST(:result AS jsonb) WHERE id=:id"),
        {"result": json.dumps(verdict), "id": run},
    )
