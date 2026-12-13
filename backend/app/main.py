import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.chat.catalog import load_catalog
from app.chat.health import router as health_router
from app.chat.routes import router as chat_router
from app.config import MAX_BODY_BYTES, ROOT, Settings, load_serve_settings
from app.db import make_engine
from app.errors import error_response, install_error_handlers
from app.keys.routes import router as keys_router
from app.logging_setup import configure_access_log
from app.metrics import router as metrics_router
from app.providers.kodikrouter import KodikRouter
from app.providers.openai_compat import OpenAICompat
from app.usage.ledger import count_rejection, record_rejection
from app.usage.routes import router as usage_router

logger = logging.getLogger(__name__)
# Own handler: uvicorn configures only its loggers, so INFO from the root would be dropped.
access_log = logging.getLogger("app.access")
CHAT_PATH = "/v1/chat/completions"


class FrontendFiles(StaticFiles):
    """The "/" mount fully matches every path, which hides a route's 405: restore it."""

    def __init__(self, app: FastAPI, directory: Path) -> None:
        super().__init__(directory=directory, html=True)
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        for route in self.app.routes:
            match, child_scope = route.matches(scope)
            if match is Match.PARTIAL:  # the route's own handler raises the 405 with Allow
                scope.update(child_scope)
                return await route.handle(scope, receive, send)
        await super().__call__(scope, receive, send)


class BodyLimit:
    """Rejects a request body over `limit` bytes before anything parses it.

    Counts the bytes actually received, so a missing or false Content-Length buys nothing. An
    oversized body is never read on: a declared length is refused untouched, a streamed one at
    the first chunk that crosses the limit, and the connection is closed.
    """

    def __init__(self, app: ASGIApp, limit: int) -> None:
        self.app, self.limit = app, limit

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        declared = dict(scope["headers"]).get(b"content-length", b"")
        if declared.isdigit() and int(declared) > self.limit:
            return await self._reject(scope, send)
        seen, started, rejected = 0, False, False

        async def counted() -> Message:
            nonlocal seen, rejected
            if rejected:
                return {"type": "http.disconnect"}
            message = await receive()
            seen += len(message.get("body", b"")) if message["type"] == "http.request" else 0
            if seen > self.limit:
                rejected = True
                if not started:
                    await self._reject(scope, send)
                return {"type": "http.disconnect"}
            return message

        async def guarded(message: Message) -> None:
            nonlocal started
            if rejected:  # the app's reaction to the disconnect it was handed
                return
            started = started or message["type"] == "http.response.start"
            await send(message)

        await self.app(scope, counted, guarded)

    async def _reject(self, scope: Scope, send: Send) -> None:
        scope.setdefault("state", {})["error_code"] = "request_too_large"
        response = error_response(
            413,
            f"Request body is larger than the {self.limit} byte limit.",
            "invalid_request_error",
            "request_too_large",
            {"Connection": "close"},
        )

        async def no_body() -> Message:
            return {"type": "http.disconnect"}

        await response(scope, no_body, send)


def create_app(
    settings: Settings | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    static_dir: Path = ROOT / "frontend" / "dist",
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Re-read `.env` at startup so a token the seed just generated is served.
        app.state.settings = active = settings or load_serve_settings()
        app.state.catalog = catalog = load_catalog()
        if (fault := active.fault) is not None:
            ids = {d.id for m in catalog.models for d in m.deployments}
            if fault.deployment_id not in ids:
                raise RuntimeError("GATEWAY_FAULT names a deployment that is not in the catalog")
            failure = "timeout" if fault.status is None else f"HTTP {fault.status}"
            logger.warning("GATEWAY_FAULT active: %s fails with %s", fault.deployment_id, failure)
        uses_compat = any(
            d.provider == "openai-compat" for m in catalog.models for d in m.deployments
        )
        compat = active.openai_compat_api_key and active.openai_compat_base_url
        if uses_compat and not compat:
            raise RuntimeError(
                "The catalog uses openai-compat: set OPENAI_COMPAT_API_KEY "
                "and OPENAI_COMPAT_BASE_URL."
            )
        # Mounted at startup, after every route, so API paths win and unknown /v1 and
        # /admin paths keep the JSON envelope.
        if (static_dir / "index.html").is_file():
            app.mount("/", FrontendFiles(app, static_dir))
        app.state.engine = make_engine(active.db_path)
        try:
            # httpx retries nothing by default; the router owns every retry.
            async with httpx.AsyncClient(transport=upstream_transport) as client:
                app.state.http = client
                app.state.providers = {
                    "kodikrouter": KodikRouter(client, active.kodikrouter_api_key)
                }
                if compat:
                    app.state.providers["openai-compat"] = OpenAICompat(
                        client, active.openai_compat_api_key, active.openai_compat_base_url
                    )
                yield
        finally:
            app.state.engine.dispose()

    configure_access_log(access_log)

    app = FastAPI(title="LLM Gateway", lifespan=lifespan)
    install_error_handlers(app)
    app.include_router(chat_router)
    app.include_router(health_router)
    app.include_router(keys_router)
    app.include_router(usage_router)
    app.include_router(metrics_router)

    # Added first, so it sits inside request_id: a 413 still gets an ID and an access-log line.
    app.add_middleware(BodyLimit, limit=settings.max_body_bytes if settings else MAX_BODY_BYTES)

    @app.middleware("http")
    async def request_id(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = rid = uuid.uuid4().hex
        began = time.monotonic()
        try:
            response = await call_next(request)
        except Exception as exc:
            # Type only: an exception message may carry request content.
            logger.error("Unhandled %s in request %s", type(exc).__name__, rid)
            response = error_response(500, "Internal gateway error.", "server_error", None)
        # A chat call the route never started: a row if the key was accepted, else a counter
        # (a client-chosen flood must not grow the ledger).
        state = request.state
        if (
            request.method == "POST"
            and request.url.path == CHAT_PATH
            and not getattr(state, "chat_started", False)
        ):
            engine, code = request.app.state.engine, getattr(state, "error_code", None)
            if getattr(state, "authenticated", False):
                await run_in_threadpool(
                    lambda: record_rejection(
                        engine,
                        rid,
                        key_id=getattr(state, "key_id", None),
                        http_status=response.status_code,
                        error_code=code,
                        latency_ms=round((time.monotonic() - began) * 1000),
                    )
                )
            else:
                await run_in_threadpool(count_rejection, engine, code)
        response.headers["X-Request-ID"] = rid
        # Path only: never the query string, headers or bodies. Streams log at headers.
        access_log.info(
            "%s %s %s %d %d",
            rid,
            request.method,
            request.url.path,
            response.status_code,
            round((time.monotonic() - began) * 1000),
        )
        return response

    return app
