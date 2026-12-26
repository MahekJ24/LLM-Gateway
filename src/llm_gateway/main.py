import asyncio
import json
import logging
import os
import ssl
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import httpx
from anyio import CapacityLimiter
from fastapi import FastAPI, Request, Response, Security
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    generate_latest,
)
from redis.asyncio import Redis
from starlette.exceptions import HTTPException

from . import (
    accounting,
    budgets,
    credentials,
    db,
    devices,
    evaluation,
    identity,
    logs,
    management,
    workspaces,
)
from .config import Settings
from .contracts import ChatRequest, ChatResponse, ErrorResponse
from .gateway import complete, unique_object
from .registry import ScopeDenied
from .reliability import Circuit
from .routing import Rejected
from .telemetry import Telemetry

log = logging.getLogger("uvicorn.error.gateway")
bearer = HTTPBearer(auto_error=False)


def failure(request: Request, status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        {
            "error": {
                "type": "gateway_error",
                "code": code,
                "message": message,
                "request_id": request.state.request_id,
                "retryable": status == 503 and code != "provider_credentials",
            }
        },
        status_code=status,
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings.from_env()
    registry = CollectorRegistry()
    telemetry = Telemetry(registry)
    blocked = Gauge(
        "gateway_provider_blocked",
        "Provider cooldown or active recovery probe",
        ["provider"],
        registry=registry,
    )
    requests = Counter(
        "gateway_http_requests",
        "Completed HTTP requests",
        ["status"],
        registry=registry,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = db.create_engine(config)
        app.state.circuits = {
            name: Circuit(provider=name) for name in ("mock", "ollama", "gemini")
        }
        app.state.hash_slots = CapacityLimiter(2)
        app.state.engine = engine
        app.state.redis = (
            Redis.from_url(
                config.redis_url.get_secret_value(),
                socket_timeout=0.75,
                socket_connect_timeout=0.5,
            )
            if config.redis_url
            else None
        )
        app.state.sessions = db.session_factory(engine)
        try:
            mounts = {}
            if config.gemini_use_env_proxy:
                mounts["https://generativelanguage.googleapis.com"] = (
                    httpx.AsyncHTTPTransport(
                        proxy=os.environ["HTTPS_PROXY"],
                        verify=ssl.create_default_context(),
                        trust_env=False,
                    )
                )
            async with httpx.AsyncClient(
                mounts=mounts,
                trust_env=False,
                timeout=config.attempt_timeout,
                follow_redirects=False,
            ) as client:
                app.state.client = client
                yield
        finally:
            if app.state.redis is not None:
                await app.state.redis.aclose()
            await engine.dispose()

    app = FastAPI(
        title="LLM Gateway",
        description="Phase 6.7 · Activity and audit history",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.include_router(management.router)
    app.include_router(budgets.router)
    app.include_router(identity.router)
    app.include_router(logs.router)
    app.include_router(workspaces.router)
    app.include_router(credentials.router)
    app.include_router(devices.router)
    app.include_router(evaluation.router)
    app.state.links = {}
    app.state.settings = config
    app.state.telemetry = telemetry

    @app.middleware("http")
    async def observe(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        started = time.monotonic()
        rid = uuid4().hex
        request.state.request_id = rid
        try:
            if request.url.path.startswith("/manage/") and request.method in {
                "POST",
                "PUT",
            }:
                try:
                    raw = await request.body()
                    if raw:
                        json.loads(raw, object_pairs_hook=unique_object)
                except (ValueError, RecursionError):
                    return failure(request, 400, "invalid_request", "Invalid JSON")
            response = await call_next(request)
        except Exception as exc:  # noqa: BLE001 - sanitize failures at the HTTP boundary
            log.error(json.dumps({"request_id": rid, "failure": type(exc).__name__}))
            response = failure(request, 500, "internal_error", "Request failed")
        response.headers["X-Request-ID"] = rid
        response.headers["Cache-Control"] = "no-store"
        if request.url.path == "/v1/chat/completions":
            telemetry.chat.labels(str(response.status_code)).observe(
                time.monotonic() - started
            )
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
                if app.state.redis is not None:
                    await app.state.redis.ping()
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
        for name, circuit in getattr(app.state, "circuits", {}).items():
            blocked.labels(name).set(
                int(circuit.probing or time.monotonic() < circuit.until)
            )
        return Response(generate_latest(registry), media_type=CONTENT_TYPE_LATEST)

    @app.get("/contract/openapi.json")
    async def contract() -> dict[str, Any]:
        return app.openapi()

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError) -> Response:
        return failure(
            request, 400, "invalid_request", "Invalid request or unsupported option"
        )

    @app.post(
        "/v1/chat/completions",
        response_model=ChatResponse,
        responses={
            n: {"model": ErrorResponse}
            for n in (400, 401, 403, 429, 500, 502, 503, 504)
        },
    )
    async def chat(
        request: Request,
        body: ChatRequest,
        auth: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
    ) -> ChatResponse | Response:
        """Use an authorized model alias or provider/model. Use auto with an authorized routing policy."""
        if not auth or len(request.headers.getlist("authorization")) != 1:
            return failure(
                request, 401, "invalid_key", "One gateway bearer key is required"
            )
        # The default JSON decoder keeps the last duplicate. Reject ambiguity
        # before using the parsed request, even with an otherwise valid key.
        try:
            json.loads(await request.body(), object_pairs_hook=unique_object)
        except (ValueError, RecursionError):
            return failure(request, 400, "invalid_request", "Ambiguous JSON payload")
        try:
            return await complete(
                app.state.sessions,
                app.state.client,
                config,
                body,
                auth.credentials,
                request.state.request_id,
                app.state.circuits,
                telemetry,
                app.state.links,
                app.state.redis,
            )
        except Rejected as exc:
            return failure(
                request, exc.status, exc.code, exc.code.replace("_", " ").capitalize()
            )

    @app.get("/v1/requests", response_model=None)
    @app.get("/v1/usage/daily", response_model=None)
    @app.get("/v1/usage", response_model=None)
    async def reports(
        request: Request,
        auth: Annotated[HTTPAuthorizationCredentials | None, Security(bearer)],
        limit: int = 20,
        cursor: str | None = None,
        period: str = "day",
        status: int | None = None,
        model: str | None = None,
        provider: str | None = None,
    ) -> Any:
        """Application-scoped metadata. Use limit/cursor for history and day/month for usage."""
        try:
            if not auth or len(request.headers.getlist("authorization")) != 1:
                raise PermissionError
            if request.url.path.endswith("/daily"):
                return await accounting.daily(app.state.sessions, auth.credentials)
            if request.url.path.endswith("/usage"):
                return await accounting.summary(
                    app.state.sessions, auth.credentials, period
                )
            return await accounting.explore(
                app.state.sessions,
                auth.credentials,
                limit,
                cursor,
                status=status,
                model=model,
                provider=provider,
            )
        except ScopeDenied:
            return failure(
                request,
                403,
                "insufficient_scope",
                "Key lacks the required report scope",
            )
        except PermissionError:
            return failure(
                request, 401, "invalid_key", "One valid gateway key is required"
            )
        except ValueError:
            return failure(request, 400, "invalid_request", "Invalid report parameters")

    app.mount(
        "/console",
        StaticFiles(directory=Path(__file__).with_name("console")),
        name="console",
    )
    page = Path(__file__).with_name("index.html").read_text()
    # Validation errors are redacted and normalized to 400 above.
    responses = app.openapi()["paths"]["/v1/chat/completions"]["post"]["responses"]
    responses.pop("422", None)
    return app
