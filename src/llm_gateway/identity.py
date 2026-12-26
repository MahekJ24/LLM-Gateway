"""Operator-authorized enrollment and recovery for a self-hosted installation."""

import secrets
from typing import Any, Literal
from uuid import uuid4

from anyio import to_thread
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from argon2.low_level import Type
from fastapi import APIRouter, HTTPException, Request
from pydantic import Field, SecretStr, field_validator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .audit import account_event, record
from .contracts import Wire
from .management import Login, normalize
from .registry import Factory, digest
from .tenancy import actor, token_hash

router = APIRouter(prefix="/manage", tags=["Identity"])
hasher = PasswordHasher(time_cost=3, memory_cost=32768, parallelism=1, type=Type.ID)
dummy = hasher.hash(secrets.token_urlsafe(32))


class Credentials(Wire):
    email: str
    password: SecretStr = Field(min_length=1, max_length=256)
    _normalize = field_validator("email")(normalize)


class Enroll(Wire):
    secret: SecretStr
    password: SecretStr = Field(min_length=15, max_length=256)


class Redeem(Credentials):
    code: SecretStr
    password: SecretStr = Field(min_length=15, max_length=256)


async def issue_code(
    factory: Factory,
    email: str,
    purpose: Literal["invite", "reset"],
    workspace: str | None = None,
) -> str:
    email = normalize(email)
    if purpose == "invite" and (
        not workspace or not workspace.strip() or len(workspace) > 80
    ):
        raise ValueError("Workspace required")
    code = purpose + "_" + secrets.token_urlsafe(32)
    async with factory.begin() as s:
        row = (
            await s.execute(
                text("SELECT enabled FROM config.accounts WHERE email=:e FOR UPDATE"),
                {"e": email},
            )
        ).first()
        if (purpose == "invite" and row) or (
            purpose == "reset" and (not row or not row.enabled)
        ):
            raise ValueError("Ineligible account")
        await s.execute(
            text("""INSERT INTO config.identity_codes(email,code_hash,purpose,workspace,expires_at)
        VALUES(:e,:h,:p,:w,now()+CASE WHEN CAST(:p AS text)='invite' THEN interval '24 hours' ELSE interval '15 minutes' END)
        ON CONFLICT(email) DO UPDATE SET code_hash=excluded.code_hash,purpose=excluded.purpose,
        workspace=excluded.workspace,expires_at=excluded.expires_at"""),
            {"e": email, "h": digest(code), "p": purpose, "w": workspace},
        )
    return code


async def revoke_all(s: AsyncSession, email: str) -> None:
    args = {"e": email, "b": digest(email)}
    await s.execute(
        text(
            "DELETE FROM config.sessions WHERE account_id=(SELECT id FROM config.accounts WHERE email=:e)"
        ),
        args,
    )
    await s.execute(text("DELETE FROM config.identity_codes WHERE email=:e"), args)
    await s.execute(text("DELETE FROM config.login_limits WHERE bucket=:b"), args)


async def set_enabled(factory: Factory, email: str, enabled: bool) -> None:
    email = normalize(email)
    async with factory.begin() as s:
        if not await s.scalar(
            text(
                "UPDATE config.accounts SET enabled=:on WHERE email=:e RETURNING true"
            ),
            {"e": email, "on": enabled},
        ):
            raise ValueError("Unknown account")
        await s.execute(
            text("""INSERT INTO operational.audit_events(workspace_id,actor_id,actor_role,category,action,request_id,target_id)
        SELECT m.workspace_id,'operator','operator','audit',:action,:rid,a.id FROM config.memberships m JOIN config.accounts a ON a.id=m.account_id WHERE a.email=:e"""),
            {
                "action": "enable-account" if enabled else "disable-account",
                "rid": uuid4().hex,
                "e": email,
            },
        )
        await revoke_all(s, email)


async def password_hash(request: Request, password: SecretStr) -> str:
    if not password.get_secret_value().strip():
        raise HTTPException(400)
    return await to_thread.run_sync(
        hasher.hash, password.get_secret_value(), limiter=request.app.state.hash_slots
    )


async def redeem(request: Request, body: Redeem, purpose: str) -> dict[str, bool]:
    factory: Factory = request.app.state.sessions
    args = {"e": body.email, "p": purpose, "h": digest(body.code.get_secret_value())}
    where = "WHERE email=:e AND purpose=:p AND code_hash=:h AND expires_at>clock_timestamp()"
    async with factory.begin() as s:
        if not await s.scalar(
            text("SELECT true FROM config.identity_codes " + where), args
        ):
            raise HTTPException(400)
    hashed = await password_hash(request, body.password)
    async with factory.begin() as s:
        if purpose == "reset" and not await s.scalar(
            text(
                "SELECT true FROM config.accounts WHERE email=:e AND enabled FOR UPDATE"
            ),
            args,
        ):
            raise HTTPException(400)
        row = (
            await s.execute(
                text(
                    "DELETE FROM config.identity_codes "
                    + where
                    + " RETURNING workspace"
                ),
                args,
            )
        ).first()
        if not row:
            raise HTTPException(400)
        params = {
            "e": body.email,
            "pw": hashed,
            "u": uuid4().hex,
            "w": uuid4().hex,
            "name": row.workspace,
        }
        if purpose == "invite":
            if not await s.scalar(
                text(
                    "INSERT INTO config.accounts(id,email,password_hash) VALUES(:u,:e,:pw) ON CONFLICT DO NOTHING RETURNING true"
                ),
                params,
            ):
                raise HTTPException(409)
            for q in (
                "INSERT INTO config.workspaces(id,name) VALUES(:w,:name)",
                "INSERT INTO config.memberships VALUES(:u,:w,'owner')",
                "INSERT INTO config.workspace_models VALUES(:w,'mock/echo')",
            ):
                await s.execute(text(q), params)
        else:
            await s.execute(
                text(
                    "UPDATE config.accounts SET password_hash=:pw,login_hash=NULL WHERE email=:e"
                ),
                params,
            )
        await account_event(s, request, body.email)
        await revoke_all(s, body.email)
    return {"ok": True}


@router.post("/register")
async def register(request: Request, body: Redeem) -> dict[str, bool]:
    return await redeem(request, body, "invite")


@router.post("/reset")
async def reset(request: Request, body: Redeem) -> dict[str, bool]:
    return await redeem(request, body, "reset")


@router.post("/enroll")
async def enroll(request: Request, body: Enroll) -> dict[str, str]:
    factory: Factory = request.app.state.sessions
    args = {"h": digest(body.secret.get_secret_value())}
    async with factory.begin() as s:
        if not await s.scalar(
            text("SELECT true FROM config.accounts WHERE login_hash=:h AND enabled"),
            args,
        ):
            raise HTTPException(401)
    hashed = await password_hash(request, body.password)
    async with factory.begin() as s:
        email = await s.scalar(
            text(
                "UPDATE config.accounts SET password_hash=:pw,login_hash=NULL WHERE login_hash=:h AND enabled RETURNING email"
            ),
            {**args, "pw": hashed},
        )
        if not email:
            raise HTTPException(401)
        try:
            if normalize(email) != email:
                raise ValueError
        except ValueError:
            raise HTTPException(400) from None
        await account_event(s, request, email)
        await revoke_all(s, email)
    return {"email": email}


async def check_password(request: Request, body: Credentials) -> str:
    factory: Factory = request.app.state.sessions
    async with factory.begin() as s:
        await s.execute(
            text("""DELETE FROM config.login_limits WHERE bucket IN
            (SELECT bucket FROM config.login_limits WHERE expires_at<=now() LIMIT 32 FOR UPDATE SKIP LOCKED)""")
        )
        args = {"b": digest(body.email), "e": body.email}
        attempts = await s.scalar(
            text("""INSERT INTO config.login_limits(bucket,attempts,expires_at) VALUES(:b,1,now()+interval '5 minutes')
        ON CONFLICT(bucket) DO UPDATE SET attempts=CASE WHEN login_limits.expires_at<=now() THEN 1 ELSE login_limits.attempts+1 END,
        expires_at=CASE WHEN login_limits.expires_at<=now() THEN excluded.expires_at ELSE login_limits.expires_at END RETURNING attempts"""),
            args,
        )
        if attempts > 5:
            raise HTTPException(429)
        hashed = await s.scalar(
            text(
                "SELECT password_hash FROM config.accounts WHERE email=:e AND enabled"
            ),
            args,
        )
    try:
        await to_thread.run_sync(
            hasher.verify,
            hashed or dummy,
            body.password.get_secret_value(),
            limiter=request.app.state.hash_slots,
        )
    except (VerificationError, InvalidHashError):
        raise HTTPException(401) from None
    if not hashed:
        raise HTTPException(401)
    return str(hashed)


@router.post("/login")
async def login(request: Request, body: Login | Credentials) -> dict[str, str]:
    factory: Factory = request.app.state.sessions
    token = "session_" + secrets.token_urlsafe(32)
    if isinstance(body, Credentials):
        predicate = "email=:e AND password_hash=:h"
        args = {"e": body.email, "h": await check_password(request, body)}
    else:
        predicate = "login_hash=:h"
        args = {"h": digest(body.secret.get_secret_value())}
    async with factory.begin() as s:
        uid = await s.scalar(
            text(
                "SELECT id FROM config.accounts WHERE enabled AND "
                + predicate
                + " FOR UPDATE"
            ),
            args,
        )
        if not uid:
            raise HTTPException(401)
        if isinstance(body, Credentials):
            await s.execute(
                text("DELETE FROM config.login_limits WHERE bucket=:b"),
                {"b": digest(body.email)},
            )
        if not await s.scalar(
            text("""INSERT INTO config.sessions(token_hash,account_id,workspace_id)
        SELECT :token,account_id,workspace_id FROM config.memberships WHERE account_id=:u AND role IN ('owner','admin','developer','viewer')
        ORDER BY (role='owner') DESC,workspace_id LIMIT 1 RETURNING true"""),
            {"token": digest(token), "u": uid},
        ):
            raise HTTPException(401)
        login_row = (
            await s.execute(
                text(
                    """SELECT t.workspace_id,m.role FROM config.sessions t JOIN config.memberships m USING(workspace_id,account_id) WHERE token_hash=:h"""
                ),
                {"h": digest(token)},
            )
        ).one()
        await record(
            s, request, login_row.workspace_id, uid, login_row.role, "security"
        )
    return {"token": token}


@router.get("/sessions")
async def sessions(request: Request) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        await actor(s, request)
        rows = await s.execute(
            text("""SELECT public_id::text id,created_at,expires_at,token_hash=:h AS current
        FROM config.sessions WHERE account_id=(SELECT account_id FROM config.sessions WHERE token_hash=:h)
        AND expires_at>now() ORDER BY created_at DESC"""),
            {"h": token_hash(request)},
        )
        return [dict(row) for row in rows.mappings()]


@router.delete("/sessions/{sid}")
async def revoke(request: Request, sid: str) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        await actor(s, request)
        rows = await s.execute(
            text("""DELETE FROM config.sessions WHERE account_id=(SELECT account_id FROM config.sessions WHERE token_hash=:h)
        AND (public_id::text=:sid OR (:sid='others' AND token_hash<>:h)) RETURNING true"""),
            {"sid": sid, "h": token_hash(request)},
        )
        if not rows.first() and sid != "others":
            raise HTTPException(404)
    return {"ok": True}


class Change(Wire):
    current: SecretStr = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=15, max_length=256)


@router.post("/password")
async def change(request: Request, body: Change) -> dict[str, bool]:
    factory: Factory = request.app.state.sessions
    async with factory.begin() as s:
        await actor(s, request, track=False)
        email = await s.scalar(
            text(
                "SELECT email FROM config.accounts a JOIN config.sessions t ON t.account_id=a.id WHERE token_hash=:h AND password_hash IS NOT NULL"
            ),
            {"h": token_hash(request)},
        )
        if not email:
            raise HTTPException(400)
    try:
        previous = await check_password(
            request, Credentials(email=email, password=body.current)
        )
    except HTTPException as exc:
        if exc.status_code == 401:
            raise HTTPException(400) from None
        raise
    hashed = await password_hash(request, body.password)
    async with factory.begin() as s:
        await actor(s, request)
        if not await s.scalar(
            text(
                "UPDATE config.accounts SET password_hash=:pw WHERE email=:e AND password_hash=:old AND enabled RETURNING true"
            ),
            {"pw": hashed, "e": email, "old": previous},
        ):
            raise HTTPException(409)
        await revoke_all(s, email)
    return {"ok": True}
