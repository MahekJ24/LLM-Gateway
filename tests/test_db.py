async def test_independent_sessions_and_lazy_pool() -> None:
    from llm_gateway.config import Settings
    from llm_gateway.db import create_engine, session_factory

    engine = create_engine(
        Settings(database_url="postgresql+asyncpg://127.0.0.1:1/test")
    )
    try:
        factory = session_factory(engine)
        async with factory() as first, factory() as second:
            assert first is not second
            assert not first.in_transaction()
            assert first.bind is second.bind is engine
            assert engine.dialect.driver == "asyncpg"
    finally:
        await engine.dispose()
