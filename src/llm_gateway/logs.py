from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy import text

from .audit import record
from .tenancy import authorize

router = APIRouter(prefix="/manage/logs", tags=["Activity"])
Category = Literal["audit", "security", "operations", "finance", "requests", "summary"]


@router.get("")
@router.get("/export")
async def read(
    request: Request,
    category: Category,
    limit: int = Query(50, ge=1, le=200),
    before: str | None = Query(None, max_length=32),
) -> JSONResponse:
    export = request.scope["route"].path.endswith("/export")
    async with request.app.state.sessions.begin() as s:
        ws = await authorize(s, request, minimum="viewer")
        user = request.state.actor
        if export and user.role != "owner":
            raise HTTPException(403)
        if (
            category in ("audit", "finance") and user.role not in ("owner", "admin")
        ) or (user.role == "viewer" and category not in ("summary", "security")):
            raise HTTPException(403)
        args: dict[str, Any] = {
            "ws": ws,
            "uid": user.uid,
            "category": category,
            "before": before,
            "limit": limit + 1,
        }
        if category == "summary":
            sql = """SELECT count(*) AS requests,count(*) FILTER(WHERE status>=400) AS failures
            FROM operational.requests WHERE created_at>now()-interval '24 hours'"""
        elif category == "requests":
            sql = """SELECT r.id AS request_id,r.created_at,r.application_id,r.status,r.reason,r.strategy,r.model_id,r.blocked,
                ARRAY(SELECT concat(a.model_id,' · ',coalesce(a.reason,'pending')) FROM operational.request_attempts a WHERE a.request_id=r.id ORDER BY attempt_number) AS attempts
                FROM operational.requests r WHERE CAST(:before AS text) IS NULL OR
                (r.created_at,r.id)<(SELECT created_at,id FROM operational.requests WHERE id=:before)
                ORDER BY r.created_at DESC,r.id DESC LIMIT :limit"""
        else:
            if before is not None:
                if (
                    not before.isascii()
                    or not before.isdigit()
                    or not 0 < int(before) < 2**63
                ):
                    raise HTTPException(400)
                args["before"] = int(before)
            restriction = ""
            if user.role != "owner" and category != "security":
                restriction = " AND actor_role<>'owner'"
            elif category == "security" and user.role != "owner":
                restriction = " AND actor_id=:uid"
            sql = (
                """SELECT * FROM operational.audit_events WHERE workspace_id=:ws AND category=:category
                AND (CAST(:before AS bigint) IS NULL OR id<:before)"""
                + restriction
                + " ORDER BY id DESC LIMIT :limit"
            )
        rows = [dict(r) for r in (await s.execute(text(sql), args)).mappings()]
        if export:
            await record(s, request, ws, user.uid, user.role, "audit", category)
        from fastapi.encoders import jsonable_encoder

        return JSONResponse(
            jsonable_encoder(
                {
                    "events": rows[:limit],
                    "next": rows[limit - 1][
                        "request_id" if category == "requests" else "id"
                    ]
                    if len(rows) > limit
                    else None,
                }
            ),
            headers={"Content-Disposition": "attachment; filename=activity.json"}
            if export
            else {},
        )
