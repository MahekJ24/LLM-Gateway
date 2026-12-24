"""Owner control plane. Console sessions and inference keys are separate."""

import secrets
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from . import registry
from .contracts import ChatRequest
from .gateway import complete
from .routing import Rejected

router = APIRouter(prefix="/manage", tags=["Workspace"])


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Login(Body):
    secret: SecretStr


class Label(Body):
    name: str = Field(min_length=1, max_length=80)


class Application(Label):
    description: str = Field(default="", max_length=500)
    environment: Literal["development", "production"] = "development"
    models: list[str] = Field(min_length=1, max_length=32)
    policy: Literal["local_only", "provider_restricted", "flexible"] = "local_only"
    providers: list[Literal["gemini", "ollama", "mock"]] = Field(default_factory=list)
    automatic: bool = False
    cross_provider: bool = False
    max_cost_micros: int | None = Field(default=None, ge=0, le=10**15)


async def create_owner(
    factory: registry.Factory,
    email: str,
    workspace: str,
    models: tuple[str, ...] = ("mock/echo",),
) -> str:
    if not workspace.strip() or "@" not in email:
        raise ValueError("Invalid owner")
    secret = "owner_" + secrets.token_urlsafe(32)
    args = {
        "user": uuid4().hex,
        "ws": uuid4().hex,
        "email": email.strip().lower(),
        "name": workspace.strip(),
        "hash": registry.digest(secret),
    }
    async with factory.begin() as s:
        for query in (
            "INSERT INTO config.accounts(id,email,login_hash) VALUES(:user,:email,:hash)",
            "INSERT INTO config.workspaces(id,name) VALUES(:ws,:name)",
            "INSERT INTO config.memberships VALUES(:user,:ws,'owner')",
        ):
            await s.execute(text(query), args)
        for model in dict.fromkeys(models):
            await s.execute(
                text("INSERT INTO config.workspace_models VALUES(:ws,:model)"),
                {**args, "model": model},
            )
    return secret


def token_hash(request: Request) -> str:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer session_"):
        raise HTTPException(401)
    return registry.digest(headers[0][7:])


async def owner(s: AsyncSession, request: Request, app_id: str | None = None) -> str:
    workspace = await s.scalar(
        text("""SELECT t.workspace_id FROM config.sessions t JOIN config.accounts a ON t.account_id=a.id
        JOIN config.memberships m ON m.account_id=t.account_id AND m.workspace_id=t.workspace_id
        WHERE token_hash=:h AND t.expires_at>now() AND a.enabled AND m.role='owner'"""),
        {"h": token_hash(request)},
    )
    if not workspace:
        raise HTTPException(401)
    if app_id is not None and not await s.scalar(
        text("""SELECT 1 FROM config.applications
        WHERE id=:app AND workspace_id=:ws FOR UPDATE"""),
        {"app": app_id, "ws": workspace},
    ):
        raise HTTPException(404)
    return str(workspace)


@router.post("/login")
async def login(request: Request, body: Login) -> dict[str, str]:
    token = "session_" + secrets.token_urlsafe(32)
    async with request.app.state.sessions.begin() as s:
        found = await s.scalar(
            text("""INSERT INTO config.sessions(token_hash,account_id,workspace_id)
            SELECT :token,a.id,m.workspace_id FROM config.accounts a JOIN config.memberships m ON m.account_id=a.id
            WHERE a.login_hash=:h AND a.enabled AND m.role='owner' AND (SELECT count(*) FROM config.memberships z WHERE z.account_id=a.id AND z.role='owner')=1 RETURNING true"""),
            {
                "token": registry.digest(token),
                "h": registry.digest(body.secret.get_secret_value()),
            },
        )
        if not found:
            raise HTTPException(401)
    return {"token": token}


@router.post("/logout")
async def logout(request: Request) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        await s.execute(
            text("DELETE FROM config.sessions WHERE token_hash=:h"),
            {"h": token_hash(request)},
        )
    return {"ok": True}


async def catalog(s: AsyncSession, workspace: str) -> list[str]:
    return list(
        await s.scalars(
            text("""SELECT m.id FROM config.workspace_models w JOIN config.models m ON w.model_id=m.id
        JOIN config.providers p ON p.id=m.provider WHERE w.workspace_id=:ws AND p.enabled AND m.enabled ORDER BY m.id"""),
            {"ws": workspace},
        )
    )


@router.get("/me")
async def me(request: Request) -> dict[str, Any]:
    async with request.app.state.sessions.begin() as s:
        ws = await owner(s, request)
        return {
            "workspace": await s.scalar(
                text("SELECT name FROM config.workspaces WHERE id=:ws"), {"ws": ws}
            ),
            "models": await catalog(s, ws),
        }


@router.get("/apps")
async def applications(request: Request) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        ws = await owner(s, request)
        rows = await s.execute(
            text("""SELECT id,name,description,environment,policy,providers,automatic,cross_provider,max_cost_micros,
            ARRAY(SELECT model_id FROM config.app_models WHERE application_id=a.id ORDER BY priority) models
            FROM config.applications a WHERE workspace_id=:ws ORDER BY created_at,id"""),
            {"ws": ws},
        )
        return [dict(row) for row in rows.mappings()]


async def save(
    request: Request, body: Application, app_id: str | None
) -> dict[str, str]:
    from sqlalchemy.exc import IntegrityError

    try:
        return await persist_application(request, body, app_id)
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(409) from None
        raise


async def persist_application(
    request: Request, body: Application, app_id: str | None
) -> dict[str, str]:
    async with request.app.state.sessions.begin() as s:
        ws = await owner(s, request, app_id)
        if set(body.models) - set(await catalog(s, ws)):
            raise HTTPException(403)
        if len(set(body.models)) != len(body.models) or (
            body.policy == "provider_restricted" and not body.providers
        ):
            raise HTTPException(400)
        if any(
            (body.policy == "local_only" and m.startswith("gemini/"))
            or (body.providers and m.split("/")[0] not in body.providers)
            for m in body.models
        ):
            raise HTTPException(400)
        aid = app_id or uuid4().hex
        args = {**body.model_dump(), "app": aid, "ws": ws}
        if app_id is None:
            await s.execute(
                text("""INSERT INTO config.applications(id,workspace_id,name,policy,providers)
                VALUES(:app,:ws,:name,:policy,:providers)"""),
                args,
            )
        await s.execute(
            text("""UPDATE config.applications SET name=:name,description=:description,environment=:environment,
            policy=:policy,providers=:providers,automatic=:automatic,cross_provider=:cross_provider,max_cost_micros=:max_cost_micros
            WHERE id=:app AND workspace_id=:ws"""),
            args,
        )
        await s.execute(
            text("DELETE FROM config.app_models WHERE application_id=:app"), args
        )
        for priority, model in enumerate(body.models):
            await s.execute(
                text("INSERT INTO config.app_models VALUES(:app,:model,:priority)"),
                {"app": aid, "model": model, "priority": priority},
            )
        await s.execute(
            text("""DELETE FROM config.api_key_permissions WHERE key_hash IN
            (SELECT key_hash FROM config.api_keys WHERE application_id=:app)"""),
            args,
        )
        await s.execute(
            text("""INSERT INTO config.api_key_permissions(key_hash,model_id,priority)
            SELECT k.key_hash,m.model_id,m.priority FROM config.api_keys k JOIN config.app_models m USING(application_id)
            WHERE k.application_id=:app AND k.revoked_at IS NULL"""),
            args,
        )
    return {"id": aid}


@router.post("/apps")
async def create(request: Request, body: Application) -> dict[str, str]:
    return await save(request, body, None)


@router.put("/apps/{aid}")
async def edit(request: Request, aid: str, body: Application) -> dict[str, str]:
    return await save(request, body, aid)


async def issue(
    request: Request, aid: str, label: str, temporary: bool = False
) -> dict[str, str]:
    key = "gw_" + secrets.token_urlsafe(32)
    args = {
        "h": registry.digest(key),
        "app": aid,
        "label": label,
        "temporary": temporary,
    }
    async with request.app.state.sessions.begin() as s:
        await owner(s, request, aid)
        kid = await s.scalar(
            text("""INSERT INTO config.api_keys(key_hash,application_id,label,temporary,expires_at)
            VALUES (:h,:app,:label,:temporary,CASE WHEN :temporary THEN now()+interval '6 minutes' END) RETURNING public_id"""),
            args,
        )
        await s.execute(
            text("""INSERT INTO config.api_key_permissions(key_hash,model_id,priority)
            SELECT :h,model_id,priority FROM config.app_models WHERE application_id=:app"""),
            args,
        )
    return {"id": str(kid), "key": key}


@router.post("/apps/{aid}/keys")
async def new_key(request: Request, aid: str, body: Label) -> dict[str, str]:
    return await issue(request, aid, body.name)


@router.delete("/apps/{aid}/keys/{kid}")
async def revoke(request: Request, aid: str, kid: str) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        await owner(s, request, aid)
        if not await s.scalar(
            text("""UPDATE config.api_keys SET revoked_at=now()
            WHERE application_id=:app AND public_id::text=:kid AND revoked_at IS NULL AND NOT temporary RETURNING true"""),
            {"app": aid, "kid": kid},
        ):
            raise HTTPException(404)
    return {"ok": True}


@router.get("/apps/{aid}/overview")
async def overview(request: Request, aid: str) -> dict[str, Any]:
    queries = {
        "keys": """SELECT public_id AS id,label AS name,created_at,revoked_at FROM config.api_keys
            WHERE application_id=:app AND NOT temporary ORDER BY created_at DESC""",
        "requests": """SELECT id,created_at,requested_model,model_id,status,latency_ms,input_tokens,output_tokens,reason
            FROM operational.requests WHERE application_id=:app ORDER BY created_at DESC,id DESC LIMIT 50""",
        "usage": """SELECT (created_at AT TIME ZONE 'UTC')::date AS day,count(*) AS requests FROM operational.requests
            WHERE application_id=:app AND created_at>=now()-interval '24 hours' GROUP BY 1 ORDER BY 1""",
        "stats": """SELECT count(*) AS requests,percentile_cont(0.95) WITHIN GROUP(ORDER BY latency_ms) AS p95,
            count(*) FILTER(WHERE status>=400) AS errors FROM operational.requests
            WHERE application_id=:app AND created_at>=now()-interval '24 hours'""",
        "tokens": """SELECT sum(a.input_tokens+a.output_tokens)::text AS tokens,count(*)-count(a.input_tokens+a.output_tokens) AS unknown,
            CASE WHEN count(a.estimated_usd)=count(*) THEN sum(a.estimated_usd)::text END AS estimated_usd
            FROM operational.request_attempts a JOIN operational.requests r ON r.id=a.request_id
            WHERE r.application_id=:app AND r.created_at>=now()-interval '24 hours'""",
        "series": """SELECT floor(extract(epoch FROM now()-created_at)/3600)::int AS age,count(*) AS calls
            FROM operational.requests WHERE application_id=:app AND created_at>now()-interval '24 hours' GROUP BY 1""",
    }
    async with request.app.state.sessions.begin() as s:
        await owner(s, request, aid)
        return {
            k: [
                dict(row)
                for row in (await s.execute(text(sql), {"app": aid})).mappings()
            ]
            for k, sql in queries.items()
        }


@router.post("/apps/{aid}/play")
async def play(request: Request, aid: str, body: ChatRequest) -> Any:
    state = request.app.state
    issued = await issue(request, aid, "Playground", True)
    try:
        return await complete(
            state.sessions,
            state.client,
            state.settings,
            body,
            issued["key"],
            request.state.request_id,
            state.circuits,
            state.telemetry,
            state.links,
        )
    except Rejected as exc:
        raise HTTPException(exc.status, exc.code) from None
    finally:
        async with state.sessions.begin() as s:
            await s.execute(
                text("DELETE FROM config.api_key_permissions WHERE key_hash=:h"),
                {"h": registry.digest(issued["key"])},
            )
            await s.execute(
                text("DELETE FROM config.api_keys WHERE key_hash=:h AND temporary"),
                {"h": registry.digest(issued["key"])},
            )
