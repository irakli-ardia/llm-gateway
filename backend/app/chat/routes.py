from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request

from app.chat.catalog import Catalog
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
