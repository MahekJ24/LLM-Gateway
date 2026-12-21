# ADR 0002 · Foundation tooling and API boundaries

Proposed for phase review. Python 3.13 is available locally and resolves the async stack with a locked uv environment. Use Ruff for format and lint, strict mypy for source typing, pytest-asyncio for independent async tests and HTTPX through Starlette TestClient. Pin the Python minor across local runs, CI and the container to allow patch updates. Use Uvicorn as the ASGI server.

Keep modules flat while they have one responsibility each. Publish the planned chat contract separately from the live API. This lets clients review the schema without advertising inference as available. Use Pydantic models for both the contract export and validation. Reject unrecognized fields and references. Operational endpoints rely on a private listener or authenticated preview. Do not put provider secrets or raw paths into logs. Keep metrics labels bounded.

Develop with failing tests first. The independent auditor owns regression tests and checks module interactions. The primary implementer fixes defects and runs the complete suite. Keep educational examples in chat.
