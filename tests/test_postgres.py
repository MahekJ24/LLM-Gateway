"""Validate the same migrated PostgreSQL contract used by readiness and CI."""

import os

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text


@pytest.fixture
def db_url() -> str:
    url = os.getenv("TEST_DATABASE_URL")
    if not url:
        pytest.skip("Set TEST_DATABASE_URL to an isolated migrated PostgreSQL database")
    return url


def test_one_migration_head() -> None:
    heads = ScriptDirectory.from_config(Config("alembic.ini")).get_heads()
    assert len(heads) == 1


async def test_migrated_schemas_and_transaction_isolation(db_url: str) -> None:
    from llm_gateway.config import Settings
    from llm_gateway.db import create_engine, session_factory

    engine = create_engine(Settings(database_url=db_url))
    factory = session_factory(engine)
    try:
        async with factory.begin() as session:
            schemas = await session.scalars(text("SELECT nspname FROM pg_namespace"))
            assert {"config", "operational", "evaluation"} <= set(schemas)
            expected = ScriptDirectory.from_config(
                Config("alembic.ini")
            ).get_current_head()
            assert (
                await session.scalar(text("SELECT version_num FROM alembic_version"))
                == expected
            )

        with pytest.raises(RuntimeError, match="cancel transaction"):
            async with factory.begin() as session:
                await session.execute(
                    text("CREATE TEMP TABLE rollback_probe (id integer)")
                )
                await session.execute(text("INSERT INTO rollback_probe VALUES (1)"))
                assert (
                    await session.scalar(text("SELECT count(*) FROM rollback_probe"))
                    == 1
                )
                raise RuntimeError("cancel transaction")
        async with factory.begin() as session:
            assert (
                await session.scalar(
                    text("SELECT to_regclass('pg_temp.rollback_probe')")
                )
                is None
            )
    finally:
        await engine.dispose()


async def test_ready_with_migrated_database(db_url: str) -> None:
    from llm_gateway.config import Settings
    from llm_gateway.main import create_app

    app = create_app(Settings(database_url=db_url))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        ready = await client.get("/health/ready")
        assert ready.status_code == 200
        assert ready.json()["status"] == "ready"


async def test_one_slot_pool_timeout_release_and_cancellation(db_url: str) -> None:
    import asyncio

    from sqlalchemy.exc import TimeoutError as PoolTimeout

    from llm_gateway.config import Settings
    from llm_gateway.db import create_engine, ready, session_factory

    engine = create_engine(
        Settings.model_validate(
            {
                "database_url": db_url,
                "pool_size": 1,
                "max_overflow": 0,
                "pool_timeout": 0.2,
            }
        )
    )
    factory = session_factory(engine)
    checked_out = asyncio.Event()

    async def hold_transaction() -> None:
        async with factory.begin() as session:
            await session.execute(text("SELECT 1"))
            checked_out.set()
            await asyncio.Event().wait()

    try:
        assert await ready(engine)
        task = asyncio.create_task(hold_transaction())
        try:
            await asyncio.wait_for(checked_out.wait(), timeout=5)
            with pytest.raises(PoolTimeout):
                await ready(engine)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert await ready(engine)
        async with factory.begin() as session:
            assert await session.scalar(text("SELECT 1")) == 1
        # The next request must have access to the sole slot after commit.
        assert await ready(engine)
    finally:
        await engine.dispose()
