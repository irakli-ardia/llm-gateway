from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request

from app.db import iso_utc
from app.errors import GatewayError
from app.keys.auth import require_admin
from app.keys.routes import SQLITE_MAX_INT
from app.usage.detail import request_detail
from app.usage.query import STATUSES, day_range, list_requests, population

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


def _plain(value: Any) -> Any:
    if isinstance(value, datetime):
        return iso_utc(value)
    if isinstance(value, Decimal):
        return format(value, "f")  # exact plain notation: str() could give "1E-7"
    return value


def _json(row: dict[str, Any]) -> dict[str, Any]:
    return {name: _plain(value) for name, value in row.items()}


@router.get("/requests")
def recent(
    request: Request,
    start: Annotated[str | None, Query(alias="from", max_length=10)] = None,
    end: Annotated[str | None, Query(alias="to", max_length=10)] = None,
    key_id: Annotated[int | None, Query(ge=1, le=SQLITE_MAX_INT)] = None,
    model: Annotated[str | None, Query(max_length=200)] = None,
    status: Annotated[str | None, Query(pattern=f"^({'|'.join(STATUSES)})$")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    before: Annotated[str | None, Query(max_length=100)] = None,
) -> Any:
    where = population(day_range(start, end), key_id, model)
    rows, next_before = list_requests(request.app.state.engine, where, status, limit, before)
    return {"data": [_json(row) for row in rows], "next_before": next_before}


@router.get("/requests/{request_id}")
def detail(request_id: str, request: Request) -> Any:
    found = request_detail(request.app.state.engine, request_id)
    if found is None:
        raise GatewayError(404, "request_not_found", "Request not found.")
    return {**_json(found), "attempts": [_json(a) for a in found["attempts"]]}
