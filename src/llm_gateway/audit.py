"""Allowlisted metadata only. Never interpolate concrete URLs or bodies."""

import re

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def record(
    s: AsyncSession,
    request: Request,
    ws: str,
    uid: str,
    role: str,
    category: str,
    target: str | None = None,
) -> None:
    path = request.scope["route"].path
    if target is None:
        target = next(
            (
                v
                for v in reversed(list(request.path_params.values()))
                if re.fullmatch(r"[0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f-]{27}", v)
            ),
            None,
        )
    await s.execute(
        text("""INSERT INTO operational.audit_events
    (workspace_id,actor_id,actor_role,category,action,request_id,target_id)
    VALUES(:ws,:uid,:role,:category,:action,:rid,:target)"""),
        {
            "ws": ws,
            "uid": uid,
            "role": role,
            "category": category,
            "action": request.method + " " + path,
            "rid": request.state.request_id,
            "target": target,
        },
    )


async def account_event(s: AsyncSession, request: Request, email: str) -> None:
    for row in await s.execute(
        text(
            """SELECT m.workspace_id,m.account_id,m.role FROM config.memberships m JOIN config.accounts a ON m.account_id=a.id WHERE a.email=:email"""
        ),
        {"email": email},
    ):
        await record(s, request, row.workspace_id, row.account_id, row.role, "security")


async def mutation(
    s: AsyncSession, request: Request, ws: str, uid: str, role: str
) -> None:
    path = request.scope["route"].path
    if request.method == "GET" and not path.endswith("/export"):
        return
    if path.endswith(("/play", "/accept", "/switch", "/workspaces")) or path.startswith(
        "/manage/logs"
    ):
        return
    section = path.split("/")[2]
    category = {
        "apps": "operations",
        "devices": "operations",
        "credentials": "security",
        "password": "security",
        "sessions": "security",
        "logout": "security",
        "budgets": "finance",
    }.get(section, "audit")
    if path.endswith("/export"):
        category = "audit"
    await record(s, request, ws, uid, role, category)
