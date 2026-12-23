from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker

from llm_gateway import accounting, registry
from llm_gateway.config import Settings
from llm_gateway.db import create_engine

History = tuple[registry.Factory, str, str]


@pytest.fixture
async def history(db_url: str) -> AsyncIterator[History]:
    engine = create_engine(Settings(database_url=db_url))
    try:
        async with engine.connect() as conn:
            await conn.execution_options(isolation_level="REPEATABLE READ")
            tx = await conn.begin()
            factory = async_sessionmaker(
                conn, join_transaction_mode="create_savepoint", expire_on_commit=False
            )
            key = await registry.provision(factory, uuid4().hex, ["demo"])
            async with factory.begin() as s:
                grant = await registry.authenticate(s, key)
                assert grant
                app = grant.app
                now = datetime.now(UTC)
                for days, status in [
                    (40, 200),
                    (40, 503),
                    (39, None),
                    (4, 200),
                    (0, 200),
                ]:
                    stamp = now - timedelta(days=days)
                    params = {
                        "id": uuid4().hex,
                        "app": app,
                        "ts": stamp,
                        "end": stamp if status else None,
                        "status": status,
                    }
                    await s.execute(
                        text("""INSERT INTO operational.requests
                    (id,application_id,created_at,requested_model,model_id,policy,reason,status,finished_at)
                    VALUES (:id,:app,:ts,'demo','mock/echo','local_only','manual',:status,:end)"""),
                        params,
                    )
                    await s.execute(
                        text("""INSERT INTO operational.request_attempts
                    (request_id,attempt_number,model_id,created_at,finished_at,status,input_tokens,output_tokens,latency_ms)
                    VALUES (:id,1,'mock/echo',:ts,:end,:status,2,3,20)"""),
                        params,
                    )
            try:
                yield factory, key, app
            finally:
                await tx.rollback()
    finally:
        await engine.dispose()


async def test_filters(history: History) -> None:
    factory, key, _ = history
    page = await accounting.explore(
        factory, key, status=200, model="mock/echo", provider="mock"
    )
    assert len(page["items"]) == 3
    assert all(item["status"] == 200 for item in page["items"])
    assert not (await accounting.explore(factory, key, provider="ollama"))["items"]
    assert not (await accounting.explore(factory, key, model="ollama/missing"))["items"]


async def test_retention(history: History) -> None:
    from llm_gateway import maintenance

    factory, key, app = history
    before = await accounting.summary(factory, key)
    monthly = await accounting.summary(factory, key, period="month")
    assert await maintenance.cleanup(factory, application_id=app) == 0
    assert await maintenance.rollup(factory, application_id=app) == 2
    assert await maintenance.cleanup(factory, application_id=app, dry_run=False) == 0
    assert await maintenance.rollup(factory, application_id=app, dry_run=False) == 2
    assert await maintenance.cleanup(factory, application_id=app) == 2
    assert len((await accounting.explore(factory, key))["items"]) == 5
    assert await maintenance.cleanup(factory, application_id=app, dry_run=False) == 2
    assert await maintenance.cleanup(factory, application_id=app, dry_run=False) == 0
    await maintenance.rollup(factory, application_id=app, dry_run=False)
    assert await accounting.summary(factory, key) == before
    archived_month = min(row["bucket"] for row in before).replace(day=1)
    if sum(row["bucket"].replace(day=1) == archived_month for row in before) > 1:
        for row in monthly:
            if row["bucket"] == archived_month:
                row.update(median_ms=None, p95_ms=None, p99_ms=None)
    assert await accounting.summary(factory, key, period="month") == monthly
    remaining = (await accounting.explore(factory, key))["items"]
    assert [r["status"] for r in remaining] == [200, 200, None]


async def test_partial_cleanup(history: History) -> None:
    from llm_gateway import maintenance

    factory, key, app = history
    before = await accounting.summary(factory, key)
    await maintenance.rollup(factory, application_id=app, dry_run=False)
    for count in (4, 3):
        assert (
            await maintenance.cleanup(
                factory, application_id=app, dry_run=False, limit=1
            )
            == 1
        )
        assert len((await accounting.explore(factory, key))["items"]) == count
        await maintenance.rollup(factory, application_id=app, dry_run=False)
        assert await accounting.summary(factory, key) == before


async def test_stale_rollup(history: History) -> None:
    from llm_gateway import maintenance

    factory, key, app = history
    await maintenance.rollup(factory, application_id=app, dry_run=False)
    async with factory.begin() as s:
        await s.execute(
            text("""UPDATE operational.request_attempts a
            SET input_tokens=99 FROM operational.requests r WHERE r.id=a.request_id
            AND r.application_id=:app AND r.status=503"""),
            {"app": app},
        )
    assert await maintenance.cleanup(factory, application_id=app, dry_run=False) == 0
    assert len((await accounting.explore(factory, key))["items"]) == 5


async def test_expire(history: History) -> None:
    from llm_gateway import maintenance

    factory, key, app = history
    async with factory.begin() as s:
        for query in (
            """UPDATE operational.request_attempts a SET created_at=a.created_at - interval '400 days',
        finished_at=a.finished_at - interval '400 days' FROM operational.requests r
        WHERE r.id=a.request_id AND r.application_id=:app AND r.created_at<now()-interval '30 days'""",
            """UPDATE operational.requests SET created_at=created_at - interval '400 days',
        finished_at=finished_at - interval '400 days' WHERE application_id=:app AND created_at<now()-interval '30 days'""",
        ):
            await s.execute(text(query), {"app": app})
    await maintenance.rollup(factory, application_id=app, dry_run=False)
    assert await maintenance.expire(factory, application_id=app) == 0
    await maintenance.cleanup(factory, application_id=app, dry_run=False, limit=1)
    assert await maintenance.expire(factory, application_id=app, dry_run=False) == 0
    await maintenance.cleanup(factory, application_id=app, dry_run=False)
    assert await maintenance.expire(factory, application_id=app) == 1
    assert await maintenance.expire(factory, application_id=app, dry_run=False) == 1
    assert await maintenance.expire(factory, application_id=app) == 0
    assert sum(r["attempts"] for r in await accounting.summary(factory, key)) == 3


async def test_filtered_cursor(history: History) -> None:
    factory, key, _ = history
    cursor = None
    ids = []
    for _ in range(3):
        page = await accounting.explore(
            factory,
            key,
            status=200,
            model="mock/echo",
            provider="mock",
            cursor=cursor,
            limit=1,
        )
        (item,) = page["items"]
        assert item["status"] == 200
        ids.append(item["id"])
        cursor = page["next_cursor"]
    assert cursor is None and len(set(ids)) == 3


async def test_correction_during_selection(
    history: History, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A correction arriving after eligibility selection must invalidate the batch."""
    from typing import Any

    from sqlalchemy.ext.asyncio import AsyncSession

    from llm_gateway import maintenance

    factory, key, app = history
    await maintenance.rollup(factory, application_id=app, dry_run=False)
    original = AsyncSession.scalars

    async def corrected(self: AsyncSession, *args: Any, **kwargs: Any) -> Any:
        rows = await original(self, *args, **kwargs)
        if "SELECT r.id FROM operational.requests" in str(args[0]):
            await self.execute(
                text("""UPDATE operational.request_attempts SET output_tokens=8
            WHERE request_id IN (SELECT id FROM operational.requests WHERE application_id=:app AND status=503)"""),
                {"app": app},
            )
        return rows

    monkeypatch.setattr(AsyncSession, "scalars", corrected)
    assert await maintenance.cleanup(factory, application_id=app, dry_run=False) == 0
    assert len((await accounting.explore(factory, key))["items"]) == 5


async def test_cleanup_has_consistent_snapshot(db_url: str) -> None:
    from typing import Any

    from sqlalchemy import event

    from llm_gateway import maintenance
    from llm_gateway.db import session_factory

    engine = create_engine(Settings(database_url=db_url))
    levels: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def isolation(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        if "FOR UPDATE OF d SKIP LOCKED" in statement:
            levels.append(conn.get_isolation_level())

    try:
        await maintenance.cleanup(
            session_factory(engine), application_id=uuid4().hex, dry_run=False
        )
        assert levels == ["REPEATABLE READ"]
    finally:
        await engine.dispose()
