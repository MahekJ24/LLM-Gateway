"""Use one short-lived async engine in the standalone migration process."""

import asyncio

from alembic import context
from sqlalchemy import Connection

from llm_gateway.config import Settings
from llm_gateway.db import create_engine


def migrate(connection: Connection) -> None:
    context.configure(
        connection=connection, include_schemas=True, version_table_schema="public"
    )
    with context.begin_transaction():
        context.run_migrations()


async def main() -> None:
    engine = create_engine(Settings.from_env())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(migrate)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    context.configure(
        url="postgresql+asyncpg://", literal_binds=True, version_table_schema="public"
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(main())
