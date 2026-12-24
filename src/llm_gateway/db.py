from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from .config import Settings

HEAD = "0013_credentials"


def create_engine(settings: Settings) -> AsyncEngine:
    return create_async_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,
        pool_size=settings.pool_size,
        max_overflow=settings.max_overflow,
        pool_timeout=settings.pool_timeout,
        hide_parameters=True,
        connect_args={"timeout": 3, "command_timeout": 3},
    )


def session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)


async def ready(engine: AsyncEngine) -> bool:
    async with engine.connect() as conn:
        return bool(
            await conn.scalar(
                text("""
            SELECT (SELECT count(*) FROM public.alembic_version)=1
            AND EXISTS (SELECT 1 FROM public.alembic_version WHERE version_num=:revision)
            AND (SELECT count(*) FROM pg_namespace WHERE nspname IN
                ('config','operational','evaluation'))=3
        """),
                {"revision": HEAD},
            )
        )
