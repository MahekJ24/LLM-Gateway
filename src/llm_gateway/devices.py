"""Owner-provisioned devices. No bearer credentials in URLs."""

import asyncio
import json
import secrets
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from pydantic import SecretStr, field_validator
from sqlalchemy import text

from .audit import record
from .gateway import unique_object
from .hub import Hello, Link, Reply
from .management import Body, Label
from .registry import Factory, digest
from .tenancy import authorize

router = APIRouter(prefix="/manage", tags=["Devices"])


class Pair(Body):
    code: SecretStr


class Approval(Label):
    allow_cloud_transit: bool

    @field_validator("allow_cloud_transit")
    @classmethod
    def consent(cls, value: bool) -> bool:
        if not value:
            raise ValueError("Explicit consent required")
        return value


@router.post("/devices")
async def register(request: Request, body: Label) -> dict[str, str]:
    code = secrets.token_urlsafe(24)
    did = uuid4().hex
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        await s.execute(
            text(
                "INSERT INTO config.devices(id,workspace_id,name,pairing_hash,issued_by) VALUES(:id,:ws,:name,:h,:issuer)"
            ),
            {
                "id": did,
                "ws": ws,
                "name": body.name,
                "h": digest(code),
                "issuer": request.state.actor.uid,
            },
        )
    return {"id": did, "code": code}


@router.post("/pair")
async def pair(request: Request, body: Pair) -> dict[str, str]:
    token = "device_" + secrets.token_urlsafe(32)
    async with request.app.state.sessions.begin() as s:
        row = (
            await s.execute(
                text(
                    """UPDATE config.devices SET pairing_hash=NULL,token_hash=:token WHERE pairing_hash=:h AND NOT revoked AND expires_at>clock_timestamp() RETURNING id,workspace_id"""
                ),
                {"h": digest(body.code.get_secret_value()), "token": digest(token)},
            )
        ).first()
        if not row:
            raise HTTPException(401)
        await record(
            s, request, row.workspace_id, row.id, "device", "operations", row.id
        )
    return {"token": token}


@router.get("/devices")
async def listing(request: Request) -> list[dict[str, Any]]:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        rows = await s.execute(
            text("""SELECT d.id,d.name,d.revoked,d.token_hash IS NOT NULL paired,d.expires_at,
        (SELECT count(*) FROM operational.request_attempts t WHERE t.device_id=d.id AND t.created_at>now()-interval '24 hours') attempts,
        ARRAY(SELECT device_model FROM config.models WHERE device_id=d.id AND enabled) approved
        FROM config.devices d WHERE workspace_id=:ws ORDER BY d.expires_at DESC"""),
            {"ws": ws},
        )
        out: list[dict[str, Any]] = []
        for row in rows.mappings():
            link = request.app.state.links.get(row["id"])
            out.append(
                dict(
                    row,
                    online=bool(link),
                    models=link.hello.models if link else [],
                    active=len(link.jobs) if link else 0,
                )
            )
        return out


@router.post("/devices/{did}/models")
async def approve(request: Request, did: str, body: Approval) -> dict[str, str]:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        if not await s.scalar(
            text(
                "SELECT true FROM config.devices WHERE id=:id AND workspace_id=:ws AND NOT revoked FOR UPDATE"
            ),
            {"id": did, "ws": ws},
        ):
            raise HTTPException(404)
        link = request.app.state.links.get(did)
        if (
            not body.allow_cloud_transit
            or not link
            or body.name not in link.hello.models
        ):
            raise HTTPException(400)
        native = f"device-{did}-{body.name}"
        mid = "ollama/" + native
        await s.execute(
            text("""INSERT INTO config.models(id,provider,native,alias,context_limit,structured,device_id,device_model,cost_micros)
        VALUES(:mid,'ollama',:native,:alias,2048,false,:did,:name,0) ON CONFLICT(device_id,device_model) DO NOTHING"""),
            {
                "mid": mid,
                "native": native,
                "alias": uuid4().hex,
                "did": did,
                "name": body.name,
            },
        )
        await s.execute(
            text(
                "INSERT INTO config.workspace_models VALUES(:ws,:mid) ON CONFLICT DO NOTHING"
            ),
            {"ws": ws, "mid": mid},
        )
    return {"id": mid}


@router.delete("/devices/{did}")
async def revoke(request: Request, did: str) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        if not await s.scalar(
            text(
                """UPDATE config.devices SET revoked=true,token_hash=NULL,pairing_hash=NULL WHERE id=:id AND workspace_id=:ws RETURNING true"""
            ),
            {"id": did, "ws": ws},
        ):
            raise HTTPException(404)
        await s.execute(
            text("UPDATE config.models SET enabled=false WHERE device_id=:id"),
            {"id": did},
        )
        await s.execute(
            text("INSERT INTO operational.device_events VALUES(:id,'revoked')"),
            {"id": did},
        )
    link = request.app.state.links.pop(did, None)
    if link:
        link.stop()
        await link.ws.close(1008)
    return {"revoked": True}


async def event(factory: Factory, did: str, kind: str) -> None:
    async with factory.begin() as s:
        await s.execute(
            text(
                "INSERT INTO operational.device_events(device_id,event) VALUES(:id,:kind)"
            ),
            {"id": did, "kind": kind},
        )


@router.websocket("/connect")
async def connect(ws: WebSocket) -> None:
    state = ws.app.state
    auth = ws.headers.get("authorization", "")
    if (
        len(ws.headers.getlist("authorization")) != 1
        or "origin" in ws.headers
        or not auth.startswith("Bearer device_")
    ):
        await ws.close(1008)
        return
    factory: Factory = state.sessions
    args = {"h": digest(auth[7:])}
    query = text("SELECT id FROM config.devices WHERE token_hash=:h AND NOT revoked")
    async with factory.begin() as s:
        did = await s.scalar(query, args)
    if not did:
        await ws.close(1008)
        return
    await ws.accept()
    link = None
    try:
        hello = Hello.model_validate(await asyncio.wait_for(read_frame(ws), 10))
        async with factory.begin() as s:
            if (
                not await s.scalar(text(str(query) + " FOR UPDATE"), args)
                or did in state.links
            ):
                raise ValueError
            link = Link(ws, hello)
            state.links[did] = link
        await event(factory, did, "connected")
        await ws.send_json({"ready": True})
        while not link.closed:
            frame = await asyncio.wait_for(read_frame(ws), 45)
            if frame == {"heartbeat": True}:
                continue
            reply = Reply.model_validate(frame)
            future = link.jobs.get(reply.id)
            if future and not future.done():
                future.set_result(reply)
    except (WebSocketDisconnect, RuntimeError):
        pass
    except (ValueError, TimeoutError, KeyError, RecursionError):
        await ws.close(1008)
    finally:
        if link:
            link.stop()
            if state.links.get(did) is link:
                del state.links[did]
            await event(factory, did, "disconnected")


async def read_frame(ws: WebSocket) -> Any:
    raw = await ws.receive_text()
    if len(raw) > 1048576:
        raise ValueError
    return json.loads(raw, object_pairs_hook=unique_object)
