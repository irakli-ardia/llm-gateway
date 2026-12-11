from decimal import Decimal, InvalidOperation
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.db import iso_utc
from app.errors import GatewayError
from app.keys.auth import require_admin
from app.keys.manage import create_key, list_keys, revoke_key
from app.keys.models import GatewayKey

router = APIRouter(prefix="/admin/keys", dependencies=[Depends(require_admin)])
SQLITE_MAX_INT = 2**63 - 1  # a larger ID cannot be bound to a query: 400, not a 500


class NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
    rate_limit_per_minute: int | None = Field(default=None, ge=1, le=1_000_000)
    budget: Annotated[str, StringConstraints(max_length=40)] | None = None  # decimal string

    @field_validator("budget")
    @classmethod
    def _budget_is_a_decimal(cls, value: str | None) -> str | None:
        try:
            ok = value is None or (Decimal(value).is_finite() and Decimal(value) >= 0)
        except InvalidOperation:
            ok = False
        if not ok:
            raise ValueError("budget must be a non-negative decimal string")
        return value


def _key_json(key: GatewayKey) -> dict[str, Any]:
    """The public view of a key: never the secret or its digest."""
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "created_at": iso_utc(key.created_at),
        "last_used_at": iso_utc(key.last_used_at),
        "revoked_at": iso_utc(key.revoked_at),
        "rate_limit_per_minute": key.rate_limit_per_minute,
        "budget": None if key.budget is None else str(key.budget),
    }


@router.post("", status_code=201)
def create(body: NewKey, request: Request) -> Any:
    budget = None if body.budget is None else Decimal(body.budget)
    engine = request.app.state.engine
    key, secret = create_key(engine, body.name, body.rate_limit_per_minute, budget)
    return {**_key_json(key), "secret": secret}  # the only response that ever carries it


@router.get("")
def list_all(request: Request) -> Any:
    return {"data": [_key_json(key) for key in list_keys(request.app.state.engine)]}


@router.delete("/{key_id}")
def revoke(key_id: Annotated[int, Path(ge=1, le=SQLITE_MAX_INT)], request: Request) -> Any:
    key = revoke_key(request.app.state.engine, key_id)
    if key is None:
        raise GatewayError(404, "key_not_found", "Gateway key not found.")
    return _key_json(key)
