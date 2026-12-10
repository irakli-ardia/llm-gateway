from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI

from app.config import Settings, load_serve_settings


def create_app(
    settings: Settings | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        # Re-read `.env` at startup so a token the seed just generated is served.
        app.state.settings = settings or load_serve_settings()
        # httpx retries nothing by default; the router owns every retry.
        async with httpx.AsyncClient(transport=upstream_transport) as client:
            app.state.http = client
            yield

    return FastAPI(title="LLM Gateway", lifespan=lifespan)
