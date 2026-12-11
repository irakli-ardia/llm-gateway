import time
from collections.abc import Callable
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.types import Receive, Scope, Send

from app.chat import router as chat_router
from app.chat.cache import cache_for, cache_key, cacheable, hit_attempt
from app.chat.catalog import Catalog
from app.chat.schemas import ChatRequest
from app.chat.stream import Relay, RelayResponse
from app.keys.auth import require_gateway_key
from app.keys.manage import enforce_limits, release_unused
from app.usage.ledger import finish_request, start_request

router = APIRouter(prefix="/v1")


async def _settle(release: Callable[[], None]) -> None:
    """Runs to the end even while the request is being cancelled: a skipped settle strands holds."""
    with anyio.CancelScope(shield=True):
        await run_in_threadpool(release)


class _ReleasingResponse(RelayResponse):
    """Settles the budget holds after the relay is finalized, however the stream ends."""

    def __init__(self, relay: Relay, release: Callable[[], None]) -> None:
        super().__init__(relay)
        self._release = release

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await _settle(self._release)


@router.get("/models")
def list_models(request: Request, _: Annotated[int, Depends(require_gateway_key)]) -> Any:
    catalog: Catalog = request.app.state.catalog
    data = [
        {"id": m.alias, "object": "model", "created": 0, "owned_by": "llm-gateway"}
        for m in catalog.models
    ]
    return {"object": "list", "data": data}


@router.post("/chat/completions")
async def chat_completions(
    body: ChatRequest,
    request: Request,
    response: Response,
    key_id: Annotated[int, Depends(require_gateway_key)],
) -> Any:
    release = await run_in_threadpool(
        enforce_limits, request.app, key_id, body, request.state.request_id
    )
    handed_off = False
    try:
        call = chat_router.Call(
            request.app.state.engine,
            request.state.request_id,
            time.monotonic(),
            request.app.state.settings.fault,
        )
        try:
            await run_in_threadpool(
                start_request, call.engine, call.request_id, key_id, body.model, body.stream
            )
        except BaseException:  # nothing was sent upstream, so nothing can have been billed
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(release_unused, call.engine, call.request_id)
            raise
        request.state.chat_started = True  # from here the router finalizes the row, not middleware
        catalog, providers = request.app.state.catalog, request.app.state.providers
        if body.stream:
            relay = await chat_router.stream(body, catalog, providers, call)
            try:
                response_ = _ReleasingResponse(relay, release)
                handed_off = True  # the response releases once the relay has been finalized
                return response_
            except BaseException:  # the response never ran, so nothing else will close the relay
                await relay.close("cancelled")
                raise
        cache = cache_for(request.app)
        ckey = cache_key(key_id, body) if cacheable(body) else None
        if ckey is not None and (entry := cache.get(ckey)) is not None:
            await run_in_threadpool(
                lambda: finish_request(
                    call.engine,
                    call.request_id,
                    outcome="success",
                    http_status=200,
                    latency_ms=round((time.monotonic() - call.started) * 1000),
                    deployment_id=entry.deployment.id,
                    final_attempt=hit_attempt(call.request_id, entry.deployment, catalog.currency),
                )
            )
            response.headers["X-Gateway-Deployment"] = entry.deployment.id
            response.headers["X-Gateway-Cache"] = "hit"
            return entry.body
        deployment, completion = await chat_router.complete(body, catalog, providers, call)
    finally:
        if not handed_off:
            await _settle(release)  # the router has finalized the row (or the call never started)
    response.headers["X-Gateway-Deployment"] = deployment.id
    # Rebuilt from the validated model: the alias replaces the upstream model, extras are dropped.
    result = {
        "id": completion.id,
        "object": completion.object,
        "created": completion.created,
        "model": body.model,
        "choices": [choice.model_dump() for choice in completion.choices],
        "usage": completion.usage.model_dump() if completion.usage else None,
    }
    if ckey is not None:
        cache.put(ckey, deployment, result)
    return result
