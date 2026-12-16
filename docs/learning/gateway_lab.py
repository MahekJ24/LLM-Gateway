# /// script
# requires-python = ">=3.11"
# dependencies = ["sqlalchemy==2.0.41", "aiosqlite==0.21.0"]
# ///
"""Run with uv run gateway_lab.py. Temporary SQLite only. No gateway or credentials."""
import asyncio
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from sqlalchemy import ForeignKey, select, text
from sqlalchemy.exc import IntegrityError, TimeoutError as PoolTimeout
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.orm.exc import DetachedInstanceError


class Base(DeclarativeBase):
    pass


class Provider(Base):
    __tablename__ = "providers"
    id: Mapped[int] = mapped_column(primary_key=True)
    enabled: Mapped[bool]


class Model(Base):
    __tablename__ = "models"
    id: Mapped[int] = mapped_column(primary_key=True)
    provider_id: Mapped[int] = mapped_column(ForeignKey("providers.id"))
    provider: Mapped[Provider] = relationship()
    enabled: Mapped[bool]


# DB-08. Both consumers must respect provider disablement.
async def eligible_ids(session):
    query = select(Model.id).join(Model.provider).where(
        Model.enabled.is_(True), Provider.enabled.is_(True)
    ).order_by(Model.id)
    return list(await session.scalars(query))


async def query_demo(factory):
    async with factory.begin() as session:
        # A copied evaluation query misses the provider check.
        old = list(await session.scalars(
            select(Model.id).where(Model.enabled.is_(True)).order_by(Model.id)
        ))
        gateway = await eligible_ids(session)
        evaluation = await eligible_ids(session)
        assert old == [1, 2] and gateway == evaluation == [1]
        print("DB-08 | copied query", old, "| shared query", evaluation)


# DB-09. Simulate an invalid first attempt number after creating a request.
async def insert_request(session):
    request_id = await session.scalar(
        text("INSERT INTO requests DEFAULT VALUES RETURNING id")
    )
    return request_id


async def transaction_demo(factory):
    for early_commit in (True, False):
        async with factory() as session:
            try:
                request_id = await insert_request(session)
                if early_commit:
                    await session.commit()  # Simulate a helper that commits too early.
                await session.execute(
                    text("INSERT INTO attempts VALUES (:id, 0)"), {"id": request_id}
                )
                await session.commit()
            except IntegrityError as exc:
                assert "CHECK constraint failed" in str(exc.orig)
                await session.rollback()
            else:
                raise AssertionError("Invalid attempt accepted")
        async with factory.begin() as check:
            count = await check.scalar(text("SELECT count(*) FROM requests"))
            assert count == int(early_commit)
            print("DB-09 | early commit", early_commit, "| orphan requests", count)
            await check.execute(text("DELETE FROM requests"))  # Reset isolated lab only.


# DB-09. A transaction around the whole endpoint can starve a second request.
async def pool_demo(factory):
    async def second_request():
        async with factory.begin() as session:
            return await session.scalar(text("SELECT 1"))

    async with factory.begin() as first:
        await first.execute(text("SELECT 1"))
        # Simulate a paused inference with the only connection still checked out.
        try:
            await second_request()
        except PoolTimeout:
            print("DB-09 | checkout during open transaction timed out")
        else:
            raise AssertionError("Expected one-slot pool exhaustion")
    # In the fixed flow, inference begins after exiting the transaction above.
    assert await second_request() == 1
    print("DB-09 | checkout after release succeeded")


@dataclass(frozen=True)
class Route:
    model_id: int
    provider_enabled: bool


async def snapshot_demo(factory):
    async with factory.begin() as session:
        model = await session.get(Model, 1)
    try:
        print(model.provider.enabled)  # Relationship was never loaded.
    except DetachedInstanceError:
        print("DB-10 | unloaded provider raised DetachedInstanceError")
    else:
        raise AssertionError("Expected detached relationship access to fail")

    async with factory.begin() as session:
        row = (await session.execute(
            select(Model.id, Provider.enabled).join(Model.provider).where(Model.id == 1)
        )).one()
        route = Route(*row)
    assert route.provider_enabled
    print("DB-10 | after session close", route)


async def main():
    with TemporaryDirectory() as directory:
        engine = create_async_engine(
            f"sqlite+aiosqlite:///{Path(directory) / 'lab.db'}",
            pool_size=1, max_overflow=0, pool_timeout=0.1,
        )
        factory = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
                await connection.execute(text("CREATE TABLE requests (id INTEGER PRIMARY KEY)"))
                await connection.execute(text(
                    "CREATE TABLE attempts (request_id INTEGER, seq INTEGER CHECK(seq > 0))"
                ))
            async with factory.begin() as session:
                for i in (1, 2):
                    session.add(Model(id=i, enabled=True, provider=Provider(id=i, enabled=i == 1)))
            await query_demo(factory)
            await transaction_demo(factory)
            await pool_demo(factory)
            await snapshot_demo(factory)
        finally:
            await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
