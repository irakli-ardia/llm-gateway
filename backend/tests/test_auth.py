from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import make_engine
from app.keys.auth import key_digest
from app.keys.models import GatewayKey


def last_used(db: Path, secret: str) -> object:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            query = select(GatewayKey.last_used_at).where(GatewayKey.key_hash == key_digest(secret))
            return session.scalars(query).one()
    finally:
        engine.dispose()


@pytest.mark.parametrize("header", [None, "Bearer", "Bearer gw_wrong", "Basic abc", "gw_x"])
def test_missing_or_invalid_key_is_401_with_request_id(
    header: str | None, client: TestClient
) -> None:
    headers = {"Authorization": header} if header else {}
    response = client.get("/v1/models", headers=headers)
    assert response.status_code == 401
    assert response.json() == {
        "error": {
            "message": "Missing or invalid gateway API key.",
            "type": "invalid_request_error",
            "param": None,
            "code": "invalid_api_key",
        }
    }
    assert len(response.headers["X-Request-ID"]) == 32


def test_revoked_key_is_401(client: TestClient, db: Path, add_key: Callable[..., str]) -> None:
    secret = add_key(revoked=True)
    response = client.get("/v1/models", headers={"Authorization": f"Bearer {secret}"})
    assert response.status_code == 401
    assert last_used(db, secret) is None


def test_valid_key_lists_models_and_sets_last_used(
    client: TestClient, db: Path, add_key: Callable[..., str]
) -> None:
    secret = add_key()
    assert last_used(db, secret) is None
    response = client.get("/v1/models", headers={"Authorization": f"Bearer {secret}"})
    assert response.status_code == 200
    assert response.json() == {
        "object": "list",
        "data": [{"id": "smart-chat", "object": "model", "created": 0, "owned_by": "llm-gateway"}],
    }
    assert response.headers["X-Request-ID"]
    assert last_used(db, secret) is not None
