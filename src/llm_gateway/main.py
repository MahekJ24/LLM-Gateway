import asyncio
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    generate_latest,
)
from starlette.exceptions import HTTPException

from . import db
from .config import Settings
from .contracts import ErrorResponse, planned_contract

log = logging.getLogger("uvicorn.error.gateway")


def failure(request: Request, status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "type": "gateway_error",
                "code": code,
                "message": message,
                "request_id": request.state.request_id,
                "retryable": status == 503,
            }
        },
        status_code=status,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings.from_env()
    registry = CollectorRegistry()
    requests = Counter(
        "gateway_http_requests",
        "Completed HTTP requests",
        ["status"],
        registry=registry,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = db.create_engine(config)
        app.state.engine = engine
        app.state.sessions = db.session_factory(engine)
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(
        title="LLM Gateway",
        description="Phase 0 · Service health and contract review",
        version="0.1.0",
        lifespan=lifespan,
    )

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        rid = uuid4().hex
        request.state.request_id = rid
        try:
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - sanitize failures at the HTTP boundary
            log.error(json.dumps({"request_id": rid, "failure": type(exc).__name__}))
            response = failure(request, 500, "internal_error", "Request failed")
        response.headers["X-Request-ID"] = rid
        response.headers["Cache-Control"] = "no-store"
        requests.labels(str(response.status_code)).inc()
        log.info(
            json.dumps(
                {
                    "request_id": rid,
                    "status": response.status_code,
                    "route": getattr(request.scope.get("route"), "path", "unmatched"),
                }
            )
        )
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request: Request, exc: HTTPException) -> Response:
        return failure(
            request,
            exc.status_code,
            "not_found" if exc.status_code == 404 else "http_error",
            "Endpoint unavailable",
        )

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    async def demo() -> str:
        return page

    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready", responses={503: {"model": ErrorResponse}})
    async def readiness(request: Request) -> Response:
        reason = "schema_mismatch"
        try:
            async with asyncio.timeout(5):
                if await db.ready(app.state.engine):
                    return JSONResponse({"status": "ready", "revision": db.HEAD})
        except Exception as exc:  # noqa: BLE001 - sanitize failures at the HTTP boundary
            reason = type(exc).__name__
        log.warning(
            json.dumps({"request_id": request.state.request_id, "readiness": reason})
        )
        return failure(
            request, 503, "database_unavailable", "Database or migration unavailable"
        )

    @app.get("/metrics", response_class=Response)
    async def metrics() -> Response:
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/contract/openapi.json")
    async def contract() -> dict[str, Any]:
        return planned_contract()

    page = Path(__file__).with_name("index.html").read_text()
    return app
