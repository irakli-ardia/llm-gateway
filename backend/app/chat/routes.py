import time
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from starlette.concurrency import run_in_threadpool

from app.chat import router as chat_router
from app.chat.catalog import Catalog
from app.chat.schemas import ChatRequest
from app.chat.stream import RelayResponse
from app.keys.auth import require_gateway_key
from app.usage.ledger import start_request

router = APIRouter(prefix="/v1")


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
    call = chat_router.Call(
        request.app.state.engine,
        request.state.request_id,
        time.monotonic(),
        request.app.state.settings.fault,
    )
    await run_in_threadpool(
        start_request, call.engine, call.request_id, key_id, body.model, body.stream
    )
    request.state.chat_started = True  # from here the router finalizes the row, not middleware
    catalog, providers = request.app.state.catalog, request.app.state.providers
    if body.stream:
        relay = await chat_router.stream(body, catalog, providers, call)
        try:
            return RelayResponse(relay)
        except BaseException:  # the response never ran, so nothing else will close the relay
            await relay.close("cancelled")
            raise
    deployment, completion = await chat_router.complete(body, catalog, providers, call)
    response.headers["X-Gateway-Deployment"] = deployment.id
    # Rebuilt from the validated model: the alias replaces the upstream model, extras are dropped.
    return {
        "id": completion.id,
        "object": completion.object,
        "created": completion.created,
        "model": body.model,
        "choices": [choice.model_dump() for choice in completion.choices],
        "usage": completion.usage.model_dump() if completion.usage else None,
    }
