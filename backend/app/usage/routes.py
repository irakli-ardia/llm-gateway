from datetime import datetime
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Depends, Request

from app.errors import GatewayError
from app.keys.auth import require_admin
from app.keys.routes import _iso
from app.usage.detail import request_detail

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return _iso(value)
    if isinstance(value, Decimal):
        return format(value, "f")  # exact plain notation: str() could give "1E-7"
    return value


def _json(row: dict[str, Any]) -> dict[str, Any]:
    return {name: _plain(value) for name, value in row.items()}


@router.get("/requests/{request_id}")
def detail(request_id: str, request: Request) -> Any:
    found = request_detail(request.app.state.engine, request_id)
    if found is None:
        raise GatewayError(404, "request_not_found", "Request not found.")
    return {**_json(found), "attempts": [_json(a) for a in found["attempts"]]}
