from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Request
from pydantic import BaseModel, ConfigDict, StringConstraints

from app.errors import GatewayError
from app.keys.auth import require_admin
from app.keys.manage import create_key, list_keys, revoke_key
from app.keys.models import GatewayKey

router = APIRouter(prefix="/admin/keys", dependencies=[Depends(require_admin)])
SQLITE_MAX_INT = 2**63 - 1  # a larger ID cannot be bound to a query: 400, not a 500


class NewKey(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    name: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite drops the offset; every stored timestamp is UTC
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _key_json(key: GatewayKey) -> dict[str, Any]:
    """The public view of a key: never the secret or its digest."""
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "created_at": _iso(key.created_at),
        "last_used_at": _iso(key.last_used_at),
        "revoked_at": _iso(key.revoked_at),
    }


@router.post("", status_code=201)
def create(body: NewKey, request: Request) -> Any:
    key, secret = create_key(request.app.state.engine, body.name)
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
