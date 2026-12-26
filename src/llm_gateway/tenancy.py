"""Resolve the actor before switching to the transaction-local console role."""

from dataclasses import dataclass
from typing import Literal

from fastapi import HTTPException, Request
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .audit import mutation
from .registry import digest

LEVEL = {"viewer": 0, "developer": 1, "admin": 2, "owner": 3}
Role = Literal["viewer", "developer", "admin", "owner"]
TEMPLATES = {
    "personal": False,
    "research": False,
    "development": True,
    "production": False,
    "privacy": False,
}


@dataclass(frozen=True)
class Actor:
    uid: str
    ws: str
    role: str
    email: str


@dataclass(frozen=True)
class Entitlements:
    owned: int | None
    applications: int | None

    @classmethod
    def for_request(cls, request: Request) -> "Entitlements":
        cfg = request.app.state.settings
        return cls(cfg.max_owned_workspaces, cfg.max_workspace_apps)

    async def check_apps(self, s: AsyncSession, ws: str) -> None:
        if self.applications is not None:
            await s.execute(
                text("SELECT id FROM config.workspaces WHERE id=:ws FOR UPDATE"),
                {"ws": ws},
            )
            n = await s.scalar(
                text("SELECT count(*) FROM config.applications WHERE workspace_id=:ws"),
                {"ws": ws},
            )
            if n >= self.applications:
                raise HTTPException(409)

    async def check_owned(self, s: AsyncSession, uid: str) -> None:
        if self.owned is not None:
            await s.execute(
                text("SELECT id FROM config.accounts WHERE id=:u FOR UPDATE"),
                {"u": uid},
            )
            n = await s.scalar(
                text(
                    "SELECT count(*) FROM config.memberships WHERE account_id=:u AND role='owner'"
                ),
                {"u": uid},
            )
            if n >= self.owned:
                raise HTTPException(409)


def token_hash(request: Request) -> str:
    headers = request.headers.getlist("authorization")
    if len(headers) != 1 or not headers[0].startswith("Bearer session_"):
        raise HTTPException(401)
    return digest(headers[0][7:])


async def actor(
    s: AsyncSession, request: Request, minimum: Role = "viewer", *, track: bool = True
) -> Actor:
    row = (
        await s.execute(
            text("""SELECT t.account_id,t.workspace_id,m.role,a.email FROM config.sessions t
    JOIN config.accounts a ON t.account_id=a.id JOIN config.memberships m ON m.account_id=t.account_id
    AND m.workspace_id=t.workspace_id WHERE t.token_hash=:h AND t.expires_at>now() AND a.enabled
    FOR SHARE OF t,m"""),
            {"h": token_hash(request)},
        )
    ).first()
    if not row or row.role not in LEVEL:
        raise HTTPException(401)
    expected = request.headers.getlist("x-workspace-id")
    if expected and expected != [row.workspace_id]:
        raise HTTPException(409)
    if LEVEL[row.role] < LEVEL[minimum]:
        raise HTTPException(403)
    if track:
        await mutation(s, request, row.workspace_id, row.account_id, row.role)
    return Actor(row.account_id, row.workspace_id, row.role, row.email)


async def scope(s: AsyncSession, ws: str) -> None:
    oid = await s.scalar(
        text("SELECT oid FROM pg_database WHERE datname=current_database()")
    )
    await s.execute(text(f"SET LOCAL ROLE gateway_console_{int(oid)}"))
    await s.execute(text("SELECT set_config('gateway.workspace',:ws,true)"), {"ws": ws})


async def authorize(
    s: AsyncSession,
    request: Request,
    app_id: str | None = None,
    *,
    minimum: Role = "developer",
) -> str:
    user = await actor(
        s, request, minimum, track=not getattr(request.state, "temporary_issue", False)
    )
    request.state.actor = user
    await scope(s, user.ws)
    if app_id is not None and not await s.scalar(
        text("""SELECT 1 FROM config.applications
    WHERE id=:app AND workspace_id=:ws FOR UPDATE"""),
        {"app": app_id, "ws": user.ws},
    ):
        raise HTTPException(404)
    return user.ws
