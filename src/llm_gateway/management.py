"""Owner control plane. Console sessions and inference keys are separate."""

import re
import secrets
from datetime import UTC, datetime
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
from .tenancy import TEMPLATES, Entitlements, actor, authorize, token_hash
from .traffic import Limits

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


def normalize(email: str) -> str:
    address = email.strip().lower()
    if len(address) > 254 or not re.fullmatch(
        r"[^\s@\x00-\x1f]+@[^\s@\x00-\x1f]+", address
    ):
        raise ValueError("Invalid email")
    return address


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
        "email": normalize(email),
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


@router.post("/logout")
async def logout(request: Request) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        await actor(s, request)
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
        ws = await authorize(s, request, minimum="viewer")
        return {
            "workspace_id": ws,
            "role": request.state.actor.role,
            "account_id": request.state.actor.uid,
            "template": await s.scalar(
                text("SELECT template FROM config.workspaces WHERE id=:ws"), {"ws": ws}
            ),
            "templates": TEMPLATES,
            "workspace": await s.scalar(
                text("SELECT name FROM config.workspaces WHERE id=:ws"), {"ws": ws}
            ),
            "models": await catalog(s, ws),
        }


@router.get("/apps")
async def applications(request: Request) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="viewer")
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
        ws = await authorize(s, request, app_id)
        if await s.scalar(
            text("SELECT template='privacy' FROM config.workspaces WHERE id=:ws"),
            {"ws": ws},
        ) and (body.policy != "local_only" or body.cross_provider):
            raise HTTPException(403)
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
            await Entitlements.for_request(request).check_apps(s, ws)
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
            WHERE k.application_id=:app AND k.revoked_at IS NULL AND (k.model_limit IS NULL OR m.model_id=ANY(k.model_limit))"""),
            args,
        )
    return {"id": aid}


@router.post("/apps")
async def create(request: Request, body: Application) -> dict[str, str]:
    return await save(request, body, None)


@router.put("/apps/{aid}")
async def edit(request: Request, aid: str, body: Application) -> dict[str, str]:
    return await save(request, body, aid)


class KeySpec(Label):
    scopes: list[Literal["inference", "requests", "usage"]] = Field(
        default=["inference"], min_length=1, max_length=3
    )
    models: list[str] | None = Field(default=None, min_length=1, max_length=32)
    expires_at: str | None = Field(default=None, max_length=64)
    max_requests: int | None = Field(default=None, ge=1, le=10**12)


class Rotation(Body):
    overlap_seconds: int = Field(ge=0, le=86400)


async def issue(
    request: Request,
    aid: str,
    label: str,
    temporary: bool = False,
    *,
    spec: KeySpec | None = None,
    rotation: tuple[str, int] | None = None,
) -> dict[str, str]:
    key = "gw_" + secrets.token_urlsafe(32)
    options = spec or KeySpec(name=label)
    async with request.app.state.sessions.begin() as s:
        request.state.temporary_issue = temporary
        await authorize(s, request, aid)
        request.state.temporary_issue = False
        allowed = list(
            await s.scalars(
                text(
                    "SELECT model_id FROM config.app_models WHERE application_id=:app ORDER BY priority"
                ),
                {"app": aid},
            )
        )
        models = options.models if options.models is not None else allowed
        if not models or set(models) - set(allowed):
            raise HTTPException(403)
        if len(models) != len(set(models)) or len(options.scopes) != len(
            set(options.scopes)
        ):
            raise HTTPException(400)
        expiry = None
        if options.expires_at is not None:
            try:
                expiry = datetime.fromisoformat(options.expires_at)
                if expiry.tzinfo is None or expiry.astimezone(UTC) <= datetime.now(UTC):
                    raise ValueError
            except (ValueError, OverflowError):
                raise HTTPException(400) from None
        args: dict[str, Any] = {
            "h": registry.digest(key),
            "app": aid,
            "label": label,
            "temporary": temporary,
            "issuer": request.state.actor.uid,
            "prefix": key[:11],
            "models": models,
            "scopes": options.scopes,
            "expires": expiry,
            "cap": options.max_requests,
            "root": None,
        }
        if rotation:
            old = (
                await s.execute(
                    text("""SELECT label,scopes,model_limit,expires_at,max_requests,
                coalesce(quota_root,public_id) AS root,rotated_at,revoked_at,
                expires_at<=clock_timestamp() AS expired FROM config.api_keys
                WHERE application_id=:app AND public_id::text=:id AND NOT temporary FOR UPDATE"""),
                    {"app": aid, "id": rotation[0]},
                )
            ).first()
            if not old:
                raise HTTPException(404)
            if old.rotated_at or old.revoked_at or old.expired:
                raise HTTPException(409)
            args.update(
                label=old.label,
                scopes=old.scopes,
                models=old.model_limit or allowed,
                expires=old.expires_at,
                cap=old.max_requests,
                root=old.root,
            )
            await s.execute(
                text("""UPDATE config.api_keys SET rotated_at=clock_timestamp(),
                expires_at=least(expires_at,clock_timestamp()+make_interval(secs=>:seconds))
                WHERE application_id=:app AND public_id::text=:id"""),
                {"app": aid, "id": rotation[0], "seconds": rotation[1]},
            )
        kid = await s.scalar(
            text("""INSERT INTO config.api_keys(key_hash,application_id,label,temporary,issued_by,
            expires_at,prefix,scopes,model_limit,max_requests,quota_root)
            VALUES(:h,:app,:label,:temporary,:issuer,CASE WHEN :temporary THEN now()+interval '6 minutes'
            ELSE CAST(:expires AS timestamptz) END,:prefix,:scopes,:models,:cap,:root) RETURNING public_id"""),
            args,
        )
        await s.execute(
            text("""INSERT INTO config.api_key_permissions(key_hash,model_id,priority)
            SELECT :h,model_id,priority FROM config.app_models WHERE application_id=:app AND model_id=ANY(CAST(:models AS text[]))"""),
            args,
        )
    return {"id": str(kid), "key": key}


@router.post("/apps/{aid}/keys")
async def new_key(request: Request, aid: str, body: KeySpec) -> dict[str, str]:
    return await issue(request, aid, body.name, spec=body)


@router.post("/apps/{aid}/keys/{kid}/rotate")
async def rotate(
    request: Request, aid: str, kid: str, body: Rotation
) -> dict[str, str]:
    return await issue(request, aid, "rotation", rotation=(kid, body.overlap_seconds))


@router.delete("/apps/{aid}/keys/{kid}")
async def revoke(request: Request, aid: str, kid: str) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, aid)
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
        "keys": """SELECT k.public_id AS id,k.label AS name,k.created_at,k.revoked_at,k.prefix,k.scopes,k.model_limit AS models,
            k.last_used_at,k.rotated_at,k.expires_at,k.max_requests,r.requests_used FROM config.api_keys k
            JOIN config.api_keys r ON r.public_id=coalesce(k.quota_root,k.public_id) AND r.application_id=k.application_id
            WHERE k.application_id=:app AND NOT k.temporary ORDER BY k.created_at DESC""",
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
        await authorize(s, request, aid, minimum="viewer")
        if request.state.actor.role == "developer":
            queries["tokens"] = (
                "SELECT tokens,unknown,NULL AS estimated_usd FROM ("
                + queries["tokens"]
                + ") t"
            )
        if request.state.actor.role == "viewer":
            queries["keys"] = queries["requests"] = "SELECT 1 WHERE false"
            queries["tokens"] = (
                "SELECT NULL AS tokens,true AS unknown,NULL AS estimated_usd"
            )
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
            state.redis,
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


TrafficLevel = Literal["workspace", "application", "key"]


async def traffic_policy(
    request: Request, level: TrafficLevel, target: str, body: Limits | None
) -> Limits:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        table, clause = {
            "workspace": ("workspaces", "id=:target AND id=:ws"),
            "application": ("applications", "id=:target AND workspace_id=:ws"),
            "key": (
                "api_keys",
                """public_id=(SELECT coalesce(k.quota_root,k.public_id)
                FROM config.api_keys k JOIN config.applications a ON a.id=k.application_id
                WHERE k.public_id::text=:target AND a.workspace_id=:ws AND NOT k.temporary)""",
            ),
        }[level]
        args = {"target": target, "ws": ws}
        if body is None:
            query = "SELECT traffic FROM config." + table + " WHERE " + clause
        else:
            args["policy"] = body.model_dump_json(exclude_none=True)
            query = (
                "UPDATE config."
                + table
                + " SET traffic=CAST(:policy AS jsonb) WHERE "
                + clause
                + " RETURNING traffic"
            )
        value = await s.scalar(text(query), args)
        if value is None:
            raise HTTPException(404)
        return Limits.model_validate(value)


@router.get("/traffic/{level}/{target}")
async def read_traffic(request: Request, level: TrafficLevel, target: str) -> Limits:
    return await traffic_policy(request, level, target, None)


@router.put("/traffic/{level}/{target}")
async def write_traffic(
    request: Request, level: TrafficLevel, target: str, body: Limits
) -> Limits:
    return await traffic_policy(request, level, target, body)
