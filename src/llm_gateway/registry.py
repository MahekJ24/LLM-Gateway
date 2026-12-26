"""Local operator commands and narrow database reads used by the gateway."""

import hashlib
import re
import secrets
from dataclasses import dataclass
from uuid import uuid4

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

Factory = async_sessionmaker[AsyncSession]


@dataclass(frozen=True)
class Grant:
    app: str
    policy: str
    providers: tuple[str, ...]
    automatic: bool = False
    cross_provider: bool = False
    max_cost_micros: int | None = None
    scopes: tuple[str, ...] = ("inference", "requests", "usage")


@dataclass(frozen=True)
class Model:
    id: str
    provider: str
    native: str
    context_limit: int
    structured: bool
    tasks: tuple[str, ...] = ()
    cost_micros: int | None = None
    device_id: str | None = None
    device_model: str | None = None


def digest(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


async def authenticate(session: AsyncSession, key: str) -> Grant | None:
    row = (
        await session.execute(
            text("""SELECT a.id,policy,providers,automatic,cross_provider,max_cost_micros,k.scopes FROM config.api_keys k
        JOIN config.applications a ON a.id=k.application_id
        WHERE key_hash=:hash AND revoked_at IS NULL
        AND (expires_at IS NULL OR expires_at>clock_timestamp())"""),
            {"hash": digest(key)},
        )
    ).first()
    return (
        Grant(
            row.id,
            row.policy,
            tuple(row.providers),
            row.automatic,
            row.cross_provider,
            row.max_cost_micros,
            tuple(row.scopes),
        )
        if row
        else None
    )


class ScopeDenied(PermissionError):
    """A valid key is missing access to this report."""


async def report_grant(session: AsyncSession, key: str, scope: str) -> Grant:
    grant = await authenticate(session, key)
    if not grant:
        raise PermissionError
    if scope not in grant.scopes:
        raise ScopeDenied
    if not await touch(session, key):
        raise PermissionError
    return grant


async def touch(session: AsyncSession, key: str) -> bool:
    return bool(
        await session.scalar(
            text("""UPDATE config.api_keys SET last_used_at=clock_timestamp()
        WHERE key_hash=:hash AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>clock_timestamp())
        RETURNING true"""),
            {"hash": digest(key)},
        )
    )


async def reserve_request(session: AsyncSession, key: str) -> bool:
    # All generations contend on one row. Never hold this lock during inference.
    return bool(
        await session.scalar(
            text("""UPDATE config.api_keys AS root
        SET requests_used=root.requests_used+1 FROM config.api_keys AS k
        WHERE k.key_hash=:hash AND root.application_id=k.application_id
        AND root.public_id=coalesce(k.quota_root,k.public_id)
        AND (root.max_requests IS NULL OR root.requests_used<root.max_requests)
        RETURNING true"""),
            {"hash": digest(key)},
        )
    )


async def resolve(session: AsyncSession, key: str, selector: str) -> Model | None:
    row = (
        await session.execute(
            text("""SELECT m.id,m.provider,m.native,m.context_limit,m.structured,m.tasks,m.cost_micros,m.device_id,m.device_model
        FROM config.models m JOIN config.providers p ON p.id=m.provider
        JOIN config.api_key_permissions g ON g.model_id=m.id
        WHERE EXISTS (SELECT 1 FROM config.api_keys k JOIN config.applications a ON a.id=k.application_id
        WHERE k.key_hash=g.key_hash AND (k.model_limit IS NULL OR m.id=ANY(k.model_limit))
        AND (a.workspace_id IS NULL OR EXISTS(SELECT FROM config.app_models am WHERE am.application_id=a.id AND am.model_id=m.id))
        AND (m.device_id IS NULL OR EXISTS
        (SELECT FROM config.devices d WHERE d.id=m.device_id AND d.workspace_id=a.workspace_id AND NOT d.revoked))
        AND (a.workspace_id IS NULL OR EXISTS (
        SELECT 1 FROM config.workspace_models w WHERE w.workspace_id=a.workspace_id AND w.model_id=m.id)))
        AND g.key_hash=:hash AND (m.alias=:model OR m.id=:model)
        AND p.enabled AND m.enabled"""),
            {"hash": digest(key), "model": selector},
        )
    ).one_or_none()
    return (
        Model(
            row.id,
            row.provider,
            row.native,
            row.context_limit,
            row.structured,
            tuple(row.tasks),
            row.cost_micros,
            row.device_id,
            row.device_model,
        )
        if row
        else None
    )


async def register(
    factory: Factory,
    provider: str,
    model: str,
    alias: str,
    context: int = 8192,
    structured: bool = True,
    *,
    tasks: tuple[str, ...] = (),
    cost_micros: int | None = None,
) -> None:
    if (
        provider not in {"ollama", "gemini"}
        or alias == "auto"
        or not all(
            re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.:-]{0,127}", v)
            for v in (model, alias)
        )
    ):
        raise ValueError("Invalid registration")
    if provider == "ollama" and (
        "cloud" in model.lower().split(":") or "-cloud" in model.lower()
    ):
        raise ValueError("Cloud models are not local")
    async with factory.begin() as s:
        await s.execute(
            text("""INSERT INTO config.models
          (id,provider,native,alias,context_limit,structured,tasks,cost_micros) VALUES (:id,:p,:n,:a,:c,:j,:tasks,:cost)"""),
            {
                "id": f"{provider}/{model}",
                "p": provider,
                "n": model,
                "a": alias,
                "c": context,
                "j": structured,
                "tasks": list(tasks),
                "cost": cost_micros,
            },
        )


async def provision(
    factory: Factory,
    name: str,
    models: list[str],
    policy: str = "local_only",
    providers: list[str] | None = None,
    *,
    automatic: bool = False,
    cross_provider: bool = False,
    max_cost_micros: int | None = None,
) -> str:
    if (
        not models
        or not name.strip()
        or policy not in {"local_only", "flexible", "provider_restricted"}
    ):
        raise ValueError("Invalid application")
    if policy == "provider_restricted" and not providers:
        raise ValueError("Explicit allowlist required")
    if providers is not None and (
        not providers or set(providers) - {"ollama", "mock", "gemini"}
    ):
        raise ValueError("Invalid allowlist")
    app = uuid4().hex
    key = "gw_" + secrets.token_urlsafe(32)
    async with factory.begin() as s:
        await s.execute(
            text(
                "INSERT INTO config.applications(id,name,policy,providers,automatic,cross_provider,max_cost_micros) VALUES (:id,:n,:p,:allowed,:auto,:cross,:cap)"
            ),
            {
                "id": app,
                "n": name,
                "p": policy,
                "allowed": providers or [],
                "auto": automatic,
                "cross": cross_provider,
                "cap": max_cost_micros,
            },
        )
        await s.execute(
            text(
                "INSERT INTO config.api_keys(key_hash,application_id) VALUES (:h,:id)"
            ),
            {"h": digest(key), "id": app},
        )
        for priority, selector in enumerate(models):
            model_id = await s.scalar(
                text(
                    "SELECT id FROM config.models WHERE (id=:q OR alias=:q) AND enabled"
                ),
                {"q": selector},
            )
            if not model_id:
                raise ValueError("Unknown model")
            await s.execute(
                text(
                    "INSERT INTO config.api_key_permissions(key_hash,model_id,priority) VALUES (:h,:m,:priority) ON CONFLICT DO NOTHING"
                ),
                {"h": digest(key), "m": model_id, "priority": priority},
            )
    return key


async def revoke(factory: Factory, key: str) -> None:
    async with factory.begin() as s:
        if not await s.scalar(
            text(
                "UPDATE config.api_keys SET revoked_at=now() WHERE key_hash=:h AND revoked_at IS NULL RETURNING true"
            ),
            {"h": digest(key)},
        ):
            raise ValueError("Inactive key")


async def history(factory: Factory, key: str) -> list[dict[str, object]]:
    async with factory.begin() as s:
        try:
            grant = await report_grant(s, key, "requests")
        except PermissionError:
            raise ValueError("Invalid key or scope") from None
        rows = await s.execute(
            text("""SELECT id,created_at,model_id,policy,strategy,blocked,status,reason,input_tokens,output_tokens,latency_ms
            FROM operational.requests WHERE application_id=:a ORDER BY created_at DESC,id DESC LIMIT 20"""),
            {"a": grant.app},
        )
        return [dict(row) for row in rows.mappings()]


async def set_enabled(
    factory: Factory, kind: str, identifier: str, enabled: bool
) -> None:
    statements = {
        "model": "UPDATE config.models SET enabled=:enabled WHERE id=:name OR alias=:name RETURNING true",
        "provider": "UPDATE config.providers SET enabled=:enabled WHERE id=:name RETURNING true",
    }
    if kind not in statements:
        raise ValueError("Invalid registry object")
    async with factory.begin() as session:
        if not await session.scalar(
            text(statements[kind]), {"name": identifier, "enabled": enabled}
        ):
            raise ValueError("Unknown registry object")


async def reconcile(factory: Factory) -> int:
    """Close one bounded batch after the inference and accounting deadlines."""
    async with factory.begin() as session:
        count = await session.scalar(
            text("""
        WITH stale AS (
            SELECT id FROM operational.requests
            WHERE finished_at IS NULL AND created_at < now()-interval '10 minutes'
            ORDER BY created_at,id LIMIT 500 FOR UPDATE SKIP LOCKED
        ), attempts AS (
            UPDATE operational.request_attempts SET reason='indeterminate',finished_at=now()
            WHERE request_id IN (SELECT id FROM stale) AND finished_at IS NULL
        ), closed AS (
            UPDATE operational.requests SET reason='indeterminate',finished_at=now()
            WHERE id IN (SELECT id FROM stale) RETURNING id
        ) SELECT count(*) FROM closed
        """)
        )
    return int(count or 0)


async def ordered(session: AsyncSession, key: str) -> list[Model]:
    rows = await session.execute(
        text("""SELECT m.id,m.provider,m.native,m.context_limit,m.structured,m.tasks,m.cost_micros,m.device_id,m.device_model
    FROM config.api_key_permissions g JOIN config.models m ON m.id=g.model_id
    JOIN config.providers p ON p.id=m.provider
    WHERE EXISTS (SELECT 1 FROM config.api_keys k JOIN config.applications a ON a.id=k.application_id
        WHERE k.key_hash=g.key_hash AND (k.model_limit IS NULL OR m.id=ANY(k.model_limit))
        AND (a.workspace_id IS NULL OR EXISTS(SELECT FROM config.app_models am WHERE am.application_id=a.id AND am.model_id=m.id))
        AND (m.device_id IS NULL OR EXISTS
        (SELECT FROM config.devices d WHERE d.id=m.device_id AND d.workspace_id=a.workspace_id AND NOT d.revoked))
        AND (a.workspace_id IS NULL OR EXISTS (
        SELECT 1 FROM config.workspace_models w WHERE w.workspace_id=a.workspace_id AND w.model_id=m.id)))
        AND g.key_hash=:hash AND g.priority IS NOT NULL AND m.enabled AND p.enabled
    ORDER BY g.priority,m.id"""),
        {"hash": digest(key)},
    )
    return [
        Model(
            row.id,
            row.provider,
            row.native,
            row.context_limit,
            row.structured,
            tuple(row.tasks),
            row.cost_micros,
            row.device_id,
            row.device_model,
        )
        for row in rows
    ]
