"""Explicit maintenance jobs. Never run from the request path."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from .registry import Factory

TODAY = "(now() AT TIME ZONE 'UTC')::date"
SCOPE = "(CAST(:app AS text) IS NULL OR d.application_id=:app)"


async def rollup(
    factory: Factory, *, dry_run: bool = True, application_id: str | None = None
) -> int:
    """Refresh complete UTC days until the first cleanup seals their totals."""
    query = f"""SELECT d.application_id,d.bucket,d.totals FROM operational.day_snapshots d
        WHERE d.complete AND d.bucket<{TODAY} AND {SCOPE}
        AND NOT EXISTS (SELECT 1 FROM operational.daily h WHERE h.application_id=d.application_id
            AND h.bucket=d.bucket AND h.sealed) ORDER BY 1,2"""
    async with factory.begin() as s:
        if dry_run:
            return int(
                await s.scalar(
                    text(f"SELECT count(*) FROM ({query}) q"), {"app": application_id}
                )
            )
        result = await s.execute(
            text(f"""INSERT INTO operational.daily(application_id,bucket,totals)
            {query} ON CONFLICT(application_id,bucket) DO UPDATE SET totals=excluded.totals
            WHERE NOT daily.sealed RETURNING bucket"""),
            {"app": application_id},
        )
        return len(result.all())


async def cleanup(
    factory: Factory,
    *,
    dry_run: bool = True,
    limit: int = 100,
    application_id: str | None = None,
) -> int:
    """Verify complete days before deleting at most one bounded batch of requests."""
    if not 1 <= limit <= 1000:
        raise ValueError("Invalid batch size")
    async with factory.begin() as s:
        # Pin the whole day, including rows outside this batch, to one snapshot.
        # Concurrent changes to locked rows abort the transaction for a safe retry.
        if isinstance(s.bind, AsyncConnection) and s.bind.in_transaction():
            if await s.bind.get_isolation_level() not in {
                "REPEATABLE READ",
                "SERIALIZABLE",
            }:
                raise ValueError("Cleanup requires a consistent snapshot")
        else:
            await s.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        # Lock summary rows in a fixed order to serialize rollups and competing jobs.
        days = await s.execute(
            text(f"""SELECT d.application_id,d.bucket FROM operational.daily d
            WHERE d.bucket<{TODAY}-30 AND {SCOPE} AND (NOT d.sealed OR d.remaining IS NOT NULL)
            AND EXISTS (SELECT 1 FROM operational.day_snapshots v
              WHERE v.application_id=d.application_id AND v.bucket=d.bucket AND v.complete
              AND v.totals=CASE WHEN d.sealed THEN d.remaining ELSE d.totals END)
            ORDER BY d.bucket,d.application_id LIMIT :n FOR UPDATE OF d SKIP LOCKED"""),
            {"app": application_id, "n": limit},
        )
        count = 0
        for app, bucket in days:
            args = {"app": app, "day": bucket, "n": limit - count}
            # Recheck under the day lock. Unfinished or changed groups are never pruned.
            ids = list(
                await s.scalars(
                    text("""SELECT r.id FROM operational.requests r
                WHERE r.application_id=:app AND (r.created_at AT TIME ZONE 'UTC')::date=:day
                AND r.finished_at IS NOT NULL AND EXISTS (
                 SELECT 1 FROM operational.daily d JOIN operational.day_snapshots v USING(application_id,bucket)
                 WHERE d.application_id=:app AND d.bucket=:day AND v.complete
                 AND v.totals=CASE WHEN d.sealed THEN d.remaining ELSE d.totals END)
                ORDER BY r.created_at,r.id LIMIT :n FOR UPDATE OF r"""),
                    args,
                )
            )
            if ids and not dry_run:
                # The first read may have waited behind a correction. Lock child rows too,
                # then verify the selected batch before deleting.
                await s.execute(
                    text("""SELECT request_id FROM operational.request_attempts
                    WHERE request_id=ANY(CAST(:ids AS text[]))
                    ORDER BY request_id,attempt_number FOR UPDATE"""),
                    {"ids": ids},
                )
                verified = await s.scalar(
                    text("""SELECT v.complete AND
                    v.totals=CASE WHEN d.sealed THEN d.remaining ELSE d.totals END
                    FROM operational.daily d JOIN operational.day_snapshots v USING(application_id,bucket)
                    WHERE d.application_id=:app AND d.bucket=:day"""),
                    args,
                )
                if not verified:
                    continue
                await s.execute(
                    text(
                        "DELETE FROM operational.request_attempts WHERE request_id=ANY(CAST(:ids AS text[]))"
                    ),
                    {"ids": ids},
                )
                await s.execute(
                    text(
                        "DELETE FROM operational.requests WHERE id=ANY(CAST(:ids AS text[]))"
                    ),
                    {"ids": ids},
                )
                await s.execute(
                    text("""UPDATE operational.daily SET sealed=true,remaining=(
                    SELECT totals FROM operational.day_snapshots WHERE application_id=:app AND bucket=:day)
                    WHERE application_id=:app AND bucket=:day"""),
                    args,
                )
            count += len(ids)
            if count == limit:
                break
        return count


async def expire(
    factory: Factory,
    *,
    dry_run: bool = True,
    limit: int = 100,
    application_id: str | None = None,
) -> int:
    """Expire only fully purged summary days beyond the reporting window."""
    if not 1 <= limit <= 1000:
        raise ValueError("Invalid batch size")
    eligible = f"""SELECT d.application_id,d.bucket FROM operational.daily d
        WHERE d.sealed AND d.remaining IS NULL AND d.bucket<{TODAY}-365 AND {SCOPE}
        AND NOT EXISTS(SELECT 1 FROM operational.requests r WHERE r.application_id=d.application_id
         AND (r.created_at AT TIME ZONE 'UTC')::date=d.bucket)
        ORDER BY d.bucket,d.application_id LIMIT :n FOR UPDATE OF d SKIP LOCKED"""
    statement = (
        "SELECT count(*) FROM eligible"
        if dry_run
        else """DELETE FROM operational.daily d USING eligible e
         WHERE d.application_id=e.application_id AND d.bucket=e.bucket RETURNING d.bucket"""
    )
    async with factory.begin() as s:
        rows = await s.execute(
            text(f"WITH eligible AS ({eligible}) {statement}"),
            {"app": application_id, "n": limit},
        )
        return int(rows.scalar_one()) if dry_run else len(rows.all())


async def prune_audit(
    factory: Factory,
    *,
    workspace: str,
    days: int = 90,
    limit: int = 500,
    apply: bool = False,
) -> int:
    if not 90 <= days <= 36500 or not 1 <= limit <= 1000:
        raise ValueError("Invalid retention window or batch size")
    async with factory.begin() as s:
        batch = """SELECT id FROM operational.audit_events WHERE workspace_id=:ws
        AND created_at<now()-make_interval(days=>:days) ORDER BY created_at,id LIMIT :limit"""
        if apply:
            await s.execute(text("SET LOCAL gateway.retention='apply'"))
            batch = (
                "DELETE FROM operational.audit_events WHERE id IN ("
                + batch
                + " FOR UPDATE SKIP LOCKED) RETURNING id"
            )
        return len(
            (
                await s.execute(
                    text(batch), {"ws": workspace, "days": days, "limit": limit}
                )
            ).all()
        )
