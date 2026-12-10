from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from app.chat import router as chat_router
from app.chat.catalog import Catalog
from app.chat.schemas import ChatRequest
from app.errors import GatewayError
from app.keys.auth import require_gateway_key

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
    _: Annotated[int, Depends(require_gateway_key)],
) -> Any:
    if body.stream:
        raise GatewayError(400, "invalid_request_error", "Streaming is not supported yet.")
    deployment, completion = await chat_router.complete(
        body, request.app.state.catalog, request.app.state.providers
    )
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
