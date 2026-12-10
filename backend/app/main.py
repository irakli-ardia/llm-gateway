import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request, Response

from app.chat.catalog import load_catalog
from app.chat.routes import router as chat_router
from app.config import Settings, load_serve_settings
from app.db import make_engine
from app.errors import error_response, install_error_handlers
from app.providers.kodikrouter import KodikRouter

logger = logging.getLogger(__name__)


def create_app(
    settings: Settings | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Re-read `.env` at startup so a token the seed just generated is served.
        app.state.settings = active = settings or load_serve_settings()
        app.state.catalog = load_catalog()
        app.state.engine = make_engine(active.db_path)
        try:
            # httpx retries nothing by default; the router owns every retry.
            async with httpx.AsyncClient(transport=upstream_transport) as client:
                app.state.http = client
                app.state.providers = {
                    "kodikrouter": KodikRouter(client, active.kodikrouter_api_key)
                }
                yield
        finally:
            app.state.engine.dispose()

    app = FastAPI(title="LLM Gateway", lifespan=lifespan)
    install_error_handlers(app)
    app.include_router(chat_router)

    @app.middleware("http")
    async def request_id(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        request.state.request_id = rid = uuid.uuid4().hex
        try:
            response = await call_next(request)
        except Exception as exc:
            # Type only: an exception message may carry request content.
            logger.error("Unhandled %s in request %s", type(exc).__name__, rid)
            response = error_response(500, "Internal gateway error.", "server_error", None)
        response.headers["X-Request-ID"] = rid
        return response

    return app
