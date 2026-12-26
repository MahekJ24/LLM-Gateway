"""Per-attempt USD reservations in the same transactions as provider accounting."""

from decimal import Decimal
from typing import Any, Literal
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import accounting, registry
from .contracts import ChatRequest
from .routing import Rejected, token_budget
from .tenancy import authorize

router = APIRouter(prefix="/manage/budgets", tags=["Provider budgets"])
MONTH = "date_trunc('month',now() AT TIME ZONE 'UTC')::date"
Level = Literal["workspace", "application", "key"]
MONEY = r"^(0|[1-9][0-9]{0,11})(\.[0-9]{1,12})?$"


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    mode: Literal["disabled", "soft", "hard", "hybrid"]
    limit_usd: str = Field(default="0", pattern=MONEY)
    thresholds: list[int] = Field(default=[50, 80, 90, 100], max_length=4)

    @model_validator(mode="after")
    def validate_fields(self) -> "Policy":
        if self.mode != "disabled" and Decimal(self.limit_usd) <= 0:
            raise ValueError("Positive limit required")
        if set(self.thresholds) - {50, 80, 90, 100} or len(self.thresholds) != len(
            set(self.thresholds)
        ):
            raise ValueError("Invalid thresholds")
        return self


class Resolution(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    actual_usd: str = Field(pattern=MONEY)


async def reserve(
    s: AsyncSession,
    key: str,
    req: ChatRequest,
    model: registry.Model,
    rates: Row[Any] | None,
    rid: str,
    number: int,
) -> str | None:
    if model.provider != "gemini":
        return None
    owner = (
        await s.execute(
            text("""SELECT a.workspace_id,a.id,coalesce(k.quota_root,k.public_id) AS root
        FROM config.api_keys k JOIN config.applications a ON a.id=k.application_id
        WHERE k.key_hash=:hash"""),
            {"hash": registry.digest(key)},
        )
    ).one()
    if owner.workspace_id is None:
        return None
    args: dict[str, Any] = {
        "ws": owner.workspace_id,
        "targets": [
            "workspace:" + owner.workspace_id,
            "application:" + owner.id,
            "key:" + str(owner.root),
        ],
    }
    # All writers acquire policy locks in the same order, before balance locks.
    policies = (
        await s.execute(
            text("""SELECT scope,mode,limit_usd FROM config.budgets
        WHERE workspace_id=:ws AND scope=ANY(:targets) AND mode!='disabled'
        ORDER BY scope FOR UPDATE"""),
            args,
        )
    ).all()
    if not policies:
        return None
    amount = None
    if rates and req.max_tokens:
        amount = accounting.estimate(
            token_budget(req, 0) - req.max_tokens,
            req.max_tokens,
            rates.input_rate,
            rates.output_rate,
        )
    reservation = uuid4().hex
    args.update(
        id=reservation,
        app=owner.id,
        scopes=[p.scope for p in policies],
        rid=rid,
        number=number,
        model=model.id,
        version=rates.version if rates else None,
        amount=amount,
        held=amount or Decimal(0),
        unknown=int(amount is None),
    )
    for policy in policies:
        if policy.mode != "soft" and amount is None:
            raise Rejected(429, "budget_unpriced" if not rates else "budget_unbounded")
        balance = (
            await s.execute(
                text(f"""INSERT INTO operational.budget_balances AS b
            (workspace_id,scope,period,held,unknown) VALUES(:ws,:scope,{MONTH},:held,:unknown)
            ON CONFLICT(workspace_id,scope,period) DO UPDATE SET held=b.held+excluded.held,unknown=b.unknown+excluded.unknown
            RETURNING spent+held AS exposure,unknown"""),
                {**args, "scope": policy.scope},
            )
        ).one()
        if policy.mode != "soft" and (
            balance.unknown or balance.exposure > policy.limit_usd
        ):
            raise Rejected(429, "budget_exceeded")
    await s.execute(
        text(f"""INSERT INTO operational.budget_reservations
        (id,workspace_id,application_id,scopes,period,request_id,attempt_number,model_id,pricing_version,amount)
        VALUES(:id,:ws,:app,:scopes,{MONTH},:rid,:number,:model,:version,:amount)"""),
        args,
    )
    return reservation


async def settle(
    s: AsyncSession, reservation: str, cost: Decimal | None, actor: str | None = None
) -> bool:
    """An uncertain dispatch keeps its hold until an admin confirms a charge."""
    row = (
        await s.execute(
            text("""SELECT *,created_at<clock_timestamp()-interval '6 minutes' AS stale
        FROM operational.budget_reservations WHERE id=:id FOR UPDATE"""),
            {"id": reservation},
        )
    ).first()
    if not row or row.state not in {"held", "uncertain"}:
        return False
    if actor and row.state == "held" and not row.stale:
        return False
    if cost is None:
        await s.execute(
            text(
                "UPDATE operational.budget_reservations SET state='uncertain' WHERE id=:id"
            ),
            {"id": reservation},
        )
        return False
    args = {
        "ws": row.workspace_id,
        "scopes": row.scopes,
        "period": row.period,
        "held": row.amount or Decimal(0),
        "unknown": int(row.amount is None),
        "cost": cost,
        "id": reservation,
        "actor": actor,
        "state": "reconciled" if actor else "settled",
    }
    policies = (
        await s.execute(
            text("""SELECT scope,mode,limit_usd,thresholds FROM config.budgets
        WHERE workspace_id=:ws AND scope=ANY(:scopes) ORDER BY scope FOR UPDATE"""),
            args,
        )
    ).all()
    if len(policies) != len(row.scopes):
        raise Rejected(500, "accounting_unconfirmed")
    for policy in policies:
        thresholds = policy.thresholds if policy.mode in ("hybrid", "soft") else []
        result = await s.scalar(
            text("""UPDATE operational.budget_balances SET
            held=held-:held,unknown=unknown-:unknown,spent=spent+:cost,
            alerts=ARRAY(SELECT DISTINCT n FROM unnest(alerts || CAST(:thresholds AS int[])) n
                WHERE n=ANY(alerts) OR (spent+:cost)*100>=n*CAST(:cap AS numeric) ORDER BY n)
            WHERE workspace_id=:ws AND scope=:scope AND period=:period RETURNING true"""),
            {
                **args,
                "scope": policy.scope,
                "thresholds": thresholds,
                "cap": policy.limit_usd,
            },
        )
        if not result:
            raise Rejected(500, "accounting_unconfirmed")
    await s.execute(
        text("""UPDATE operational.budget_reservations
        SET actual=:cost,state=:state,resolved_by=:actor,finished_at=clock_timestamp() WHERE id=:id"""),
        args,
    )
    return True


async def manage(
    request: Request, level: Level, target: str, policy: Policy | None
) -> dict[str, Any]:
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="admin")
        query = {
            "workspace": "SELECT id FROM config.workspaces WHERE id=:target AND id=:ws",
            "application": "SELECT id FROM config.applications WHERE id=:target AND workspace_id=:ws",
            "key": """SELECT coalesce(k.quota_root,k.public_id)::text FROM config.api_keys k
                JOIN config.applications a ON a.id=k.application_id
                WHERE k.public_id::text=:target AND a.workspace_id=:ws AND NOT k.temporary""",
        }[level]
        canonical = await s.scalar(text(query), {"target": target, "ws": ws})
        if not canonical:
            raise HTTPException(404)
        args = {"ws": ws, "scope": level + ":" + canonical}
        if policy:
            await s.execute(
                text("""INSERT INTO config.budgets(workspace_id,scope,mode,limit_usd,thresholds)
                VALUES(:ws,:scope,:mode,:cap,:thresholds) ON CONFLICT(workspace_id,scope) DO UPDATE
                SET mode=excluded.mode,limit_usd=excluded.limit_usd,thresholds=excluded.thresholds"""),
                {
                    **args,
                    "mode": policy.mode,
                    "cap": Decimal(policy.limit_usd),
                    "thresholds": sorted(policy.thresholds),
                },
            )
        row = (
            await s.execute(
                text(f"""SELECT p.mode,p.limit_usd,p.thresholds,b.spent,b.held,b.unknown,b.alerts
            FROM config.budgets p LEFT JOIN operational.budget_balances b ON b.workspace_id=p.workspace_id
            AND b.scope=p.scope AND b.period={MONTH} WHERE p.workspace_id=:ws AND p.scope=:scope"""),
                args,
            )
        ).first()
        if not row:
            return {
                **Policy(mode="disabled").model_dump(),
                "spent_usd": "0",
                "reserved_usd": "0",
                "unknown": 0,
                "alerts": [],
                "pending": [],
            }
        pending = (
            await s.execute(
                text("""SELECT id,period,request_id,attempt_number,model_id,pricing_version,created_at,amount::text AS held_usd
            FROM operational.budget_reservations WHERE workspace_id=:ws AND :scope=ANY(scopes)
            AND (state='uncertain' OR (state='held' AND created_at<clock_timestamp()-interval '6 minutes'))
            ORDER BY created_at LIMIT 50"""),
                args,
            )
        ).mappings()
        return {
            "mode": row.mode,
            "limit_usd": format(row.limit_usd, "f"),
            "thresholds": row.thresholds,
            "spent_usd": format(row.spent or Decimal(0), "f"),
            "reserved_usd": format(row.held or Decimal(0), "f"),
            "unknown": row.unknown or 0,
            "alerts": row.alerts or [],
            "pending": [dict(item) for item in pending],
        }


@router.get("/{level}/{target}")
async def get_budget(request: Request, level: Level, target: str) -> dict[str, Any]:
    return await manage(request, level, target, None)


@router.put("/{level}/{target}")
async def put_budget(
    request: Request, level: Level, target: str, body: Policy
) -> dict[str, Any]:
    return await manage(request, level, target, body)


@router.post("/reconcile/{reservation}")
async def reconcile(
    request: Request, reservation: str, body: Resolution
) -> dict[str, bool]:
    async with request.app.state.sessions.begin() as s:
        await authorize(s, request, minimum="admin")
        if not await settle(
            s, reservation, Decimal(body.actual_usd), request.state.actor.uid
        ):
            raise HTTPException(409)
    return {"ok": True}
