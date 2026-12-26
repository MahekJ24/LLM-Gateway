"""Account-level workspace discovery and permission-checked team operations."""

import secrets
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import SecretStr, field_validator
from sqlalchemy import text

from .audit import record
from .management import Body, Label, normalize
from .registry import digest
from .tenancy import LEVEL, Entitlements, actor, token_hash

router = APIRouter(prefix="/manage", tags=["Workspaces"])


class Workspace(Label):
    template: Literal[
        "personal", "research", "development", "production", "privacy"
    ] = "personal"


class ChangeRole(Body):
    role: Literal["admin", "developer", "viewer"]


class Invite(ChangeRole):
    email: str
    _validate = field_validator("email")(normalize)


class Accept(Body):
    code: SecretStr


@router.get("/workspaces")
async def listing(request: Request) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request)
        rows = await s.execute(
            text("""SELECT w.id,w.name,w.template,w.template_version,m.role,w.id=:ws AS current
        FROM config.workspaces w JOIN config.memberships m ON m.workspace_id=w.id
        WHERE account_id=:u AND role<>'member' ORDER BY w.name,w.id"""),
            {"u": user.uid, "ws": user.ws},
        )
        return [dict(row) for row in rows.mappings()]


@router.post("/workspaces")
async def create(request: Request, body: Workspace) -> dict[str, str]:
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request)
        await Entitlements.for_request(request).check_owned(s, user.uid)
        wid = uuid4().hex
        for query in (
            "INSERT INTO config.workspaces(id,name,template) VALUES(:ws,:n,:t)",
            "INSERT INTO config.memberships VALUES(:u,:ws,'owner')",
            "INSERT INTO config.workspace_models VALUES(:ws,'mock/echo')",
        ):
            await s.execute(
                text(query),
                {"ws": wid, "n": body.name, "t": body.template, "u": user.uid},
            )
        await record(s, request, wid, user.uid, "owner", "audit")
    return {"id": wid}


@router.post("/workspaces/{wid}/switch")
async def switch(request: Request, wid: str) -> dict[str, str]:
    async with request.app.state.sessions.begin() as s:
        await s.execute(
            text("SELECT 1 FROM config.sessions WHERE token_hash=:h FOR UPDATE"),
            {"h": token_hash(request)},
        )
        user = await actor(s, request)
        if not await s.scalar(
            text("""UPDATE config.sessions SET workspace_id=:ws WHERE token_hash=:h AND EXISTS
        (SELECT FROM config.memberships WHERE workspace_id=:ws AND account_id=:u AND role<>'member') RETURNING true"""),
            {"ws": wid, "u": user.uid, "h": token_hash(request)},
        ):
            raise HTTPException(404)
        role = await s.scalar(
            text(
                "SELECT role FROM config.memberships WHERE workspace_id=:ws AND account_id=:uid"
            ),
            {"ws": wid, "uid": user.uid},
        )
        await record(s, request, wid, user.uid, role, "security")
    return {"id": wid}


@router.get("/members")
async def members(request: Request) -> dict[str, Any]:
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request, "admin")
        rows = await s.execute(
            text("""SELECT m.account_id AS id,a.email,m.role FROM config.memberships m JOIN config.accounts a ON a.id=m.account_id
        WHERE m.workspace_id=:ws AND role<>'member' ORDER BY a.email"""),
            {"ws": user.ws},
        )
        pending = await s.execute(
            text("""SELECT id,email,role,expires_at FROM config.invitations WHERE workspace_id=:ws
            AND expires_at>now() ORDER BY email"""),
            {"ws": user.ws},
        )
        return {
            "members": [dict(r) for r in rows.mappings()],
            "pending": [dict(r) for r in pending.mappings()],
        }


@router.post("/invitations")
async def invite(request: Request, body: Invite) -> dict[str, str]:
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request, "admin")
        if LEVEL[body.role] >= LEVEL[user.role]:
            raise HTTPException(403)
        code = "team_" + secrets.token_urlsafe(32)
        params = {
            "ws": user.ws,
            "u": user.uid,
            "e": body.email,
            "r": body.role,
            "id": uuid4().hex,
            "hash": digest(code),
        }
        if await s.scalar(
            text("""SELECT true FROM config.memberships m JOIN config.accounts a ON a.id=m.account_id
        WHERE a.email=:e AND m.workspace_id=:ws"""),
            params,
        ):
            raise HTTPException(409)
        if not await s.scalar(
            text("""INSERT INTO config.invitations(id,workspace_id,email,role,inviter,code_hash)
        VALUES(:id,:ws,:e,:r,:u,:hash) ON CONFLICT(workspace_id,email) DO UPDATE
        SET id=excluded.id,role=excluded.role,inviter=excluded.inviter,code_hash=excluded.code_hash,expires_at=excluded.expires_at
        WHERE config.invitations.role<>'admin' OR :is_owner RETURNING true"""),
            {**params, "is_owner": user.role == "owner"},
        ):
            raise HTTPException(403)
    return {"id": params["id"], "code": code}


@router.delete("/invitations/{iid}")
async def cancel(request: Request, iid: str) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request, "admin")
        if not await s.scalar(
            text(
                "DELETE FROM config.invitations WHERE workspace_id=:ws AND id=:id AND (role<>'admin' OR :is_owner) RETURNING true"
            ),
            {"ws": user.ws, "id": iid, "is_owner": user.role == "owner"},
        ):
            raise HTTPException(404)
    return {"ok": True}


@router.post("/invitations/accept")
async def accept(request: Request, body: Accept) -> dict[str, str]:
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request)
        invite_row = (
            await s.execute(
                text("""DELETE FROM config.invitations i USING config.memberships m,config.accounts a
        WHERE i.code_hash=:h AND i.email=:e AND i.expires_at>clock_timestamp()
        AND a.id=i.inviter AND a.enabled AND m.workspace_id=i.workspace_id AND m.account_id=a.id
        AND (m.role='owner' OR (m.role='admin' AND i.role<>'admin')) RETURNING i.workspace_id,i.role"""),
                {"h": digest(body.code.get_secret_value()), "e": user.email},
            )
        ).first()
        if not invite_row:
            raise HTTPException(404)
        if not await s.scalar(
            text(
                "INSERT INTO config.memberships VALUES(:u,:ws,:role) ON CONFLICT DO NOTHING RETURNING true"
            ),
            {"u": user.uid, "ws": invite_row.workspace_id, "role": invite_row.role},
        ):
            raise HTTPException(409)
        await record(
            s, request, invite_row.workspace_id, user.uid, invite_row.role, "audit"
        )
    return {"id": invite_row.workspace_id}


async def modify(request: Request, uid: str, role: str | None) -> dict[str, bool]:
    retired: list[str] = []
    async with request.app.state.sessions.begin() as s:
        user = await actor(s, request, "admin")
        if user.uid == uid or role and LEVEL[role] >= LEVEL[user.role]:
            raise HTTPException(403)
        params = {"u": uid, "ws": user.ws, "role": role}
        previous = await s.scalar(
            text(
                "SELECT role FROM config.memberships WHERE workspace_id=:ws AND account_id=:u FOR UPDATE"
            ),
            params,
        )
        if previous not in LEVEL:
            raise HTTPException(404)
        if LEVEL[previous] >= LEVEL[user.role]:
            raise HTTPException(403)
        if role is None or LEVEL[role] < LEVEL[previous]:
            await s.execute(
                text(
                    "DELETE FROM config.invitations WHERE inviter=:u AND workspace_id=:ws"
                ),
                params,
            )
            await s.execute(
                text("""UPDATE config.api_keys SET revoked_at=now() WHERE issued_by=:u AND revoked_at IS NULL
            AND application_id IN (SELECT id FROM config.applications WHERE workspace_id=:ws)"""),
                params,
            )
            retired = list(
                await s.scalars(
                    text("""UPDATE config.devices SET revoked=true,token_hash=NULL,pairing_hash=NULL
            WHERE issued_by=:u AND workspace_id=:ws AND NOT revoked RETURNING id"""),
                    params,
                )
            )
            for did in retired:
                await s.execute(
                    text("UPDATE config.models SET enabled=false WHERE device_id=:id"),
                    {"id": did},
                )
                await s.execute(
                    text(
                        "INSERT INTO operational.device_events(device_id,event) VALUES(:id,'revoked')"
                    ),
                    {"id": did},
                )
        query = (
            "DELETE FROM config.memberships"
            if role is None
            else "UPDATE config.memberships SET role=:role"
        )
        await s.execute(
            text(query + " WHERE workspace_id=:ws AND account_id=:u"), params
        )
    for did in retired:
        link = request.app.state.links.pop(did, None)
        if link:
            link.stop()
            await link.ws.close(1008)
    return {"ok": True}


@router.put("/members/{uid}")
async def change(request: Request, uid: str, body: ChangeRole) -> dict[str, bool]:
    return await modify(request, uid, body.role)


@router.delete("/members/{uid}")
async def remove(request: Request, uid: str) -> dict[str, bool]:
    return await modify(request, uid, None)
