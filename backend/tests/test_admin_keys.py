from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import make_engine
from app.keys.auth import key_digest
from app.keys.models import GatewayKey
from app.usage.models import ChatRequest

ADMIN = {"Authorization": "Bearer admin-test-token"}  # the `client` fixture's admin token
INVALID_ADMIN = {
    "error": {
        "message": "Missing or invalid admin token.",
        "type": "invalid_request_error",
        "param": None,
        "code": "invalid_admin_token",
    }
}


def bearer(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def create(client: TestClient, name: str = "ops") -> dict[str, Any]:
    response = client.post("/admin/keys", json={"name": name}, headers=ADMIN)
    assert response.status_code == 201
    body: dict[str, Any] = response.json()
    return body


def listed(client: TestClient) -> list[dict[str, Any]]:
    response = client.get("/admin/keys", headers=ADMIN)
    assert response.status_code == 200
    data: list[dict[str, Any]] = response.json()["data"]
    return data


def stored(db: Path) -> list[GatewayKey]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            return list(session.scalars(select(GatewayKey)))
    finally:
        engine.dispose()


def chat_rows(db: Path) -> int:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            return session.scalar(select(func.count()).select_from(ChatRequest)) or 0
    finally:
        engine.dispose()


def is_utc(value: str) -> bool:
    return value.endswith("Z") and datetime.fromisoformat(value).utcoffset() is not None


@pytest.mark.parametrize(
    "header", [None, "Bearer", "Bearer wrong", "Basic admin-test-token", "admin-test-token"]
)
@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", "/admin/keys"), ("POST", "/admin/keys"), ("DELETE", "/admin/keys/1")],
)
def test_admin_routes_need_the_admin_token(
    client: TestClient, db: Path, header: str | None, method: str, path: str
) -> None:
    headers = {"Authorization": header} if header else {}
    # An invalid body too: the 401 comes first and nothing is validated or written.
    response = client.request(method, path, headers=headers, json={"bad": 1})
    assert response.status_code == 401
    assert response.json() == INVALID_ADMIN
    assert response.headers["X-Request-ID"]
    assert stored(db) == []
    assert chat_rows(db) == 0  # admin calls are not chat requests


def test_credentials_are_not_interchangeable(
    client: TestClient, add_key: Callable[..., str]
) -> None:
    gateway_key = add_key()
    assert client.get("/admin/keys", headers=bearer(gateway_key)).json() == INVALID_ADMIN
    response = client.get("/v1/models", headers=ADMIN)
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_create_shows_the_secret_once_and_stores_only_its_digest(
    client: TestClient, db: Path
) -> None:
    body = create(client, "  ops team  ")
    secret = body.pop("secret")
    assert secret.startswith("gw_") and secret.startswith(body["prefix"])
    assert body["name"] == "ops team"
    assert body["last_used_at"] is None and body["revoked_at"] is None
    assert is_utc(body["created_at"])

    [row] = stored(db)
    assert row.id == body["id"] and row.key_hash == key_digest(secret)
    assert secret not in {row.name, row.prefix, row.key_hash}
    assert listed(client) == [body]  # never the secret or the digest again

    assert client.get("/v1/models", headers=bearer(secret)).status_code == 200
    [used] = listed(client)
    assert is_utc(used["last_used_at"])


def test_list_is_newest_first_and_includes_revoked_keys(client: TestClient) -> None:
    first, second = create(client, "first"), create(client, "second")
    assert client.delete(f"/admin/keys/{first['id']}", headers=ADMIN).status_code == 200
    keys = listed(client)
    assert [k["name"] for k in keys] == ["second", "first"]
    assert keys[0]["id"] == second["id"] and keys[0]["revoked_at"] is None
    assert is_utc(keys[1]["revoked_at"])
    fields = {"id", "name", "prefix", "created_at", "last_used_at", "revoked_at"}
    fields |= {"rate_limit_per_minute", "budget", "held_amount"}
    assert all(set(k) == fields for k in keys)


def test_no_keys_yet_is_an_empty_list(client: TestClient) -> None:
    assert listed(client) == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"name": ""},
        {"name": "   "},
        {"name": "x" * 101},
        {"name": 123},
        {"name": "ok", "extra": 1},
        ["ok"],
    ],
)
def test_invalid_name_is_400(client: TestClient, db: Path, body: object) -> None:
    response = client.post("/admin/keys", json=body, headers=ADMIN)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_request_error"
    assert stored(db) == []


def test_name_of_100_characters_is_accepted(client: TestClient) -> None:
    assert create(client, "x" * 100)["name"] == "x" * 100


def test_revoke_is_idempotent_and_the_old_key_gets_401(client: TestClient) -> None:
    body = create(client)
    secret = body.pop("secret")
    revoked = client.delete(f"/admin/keys/{body['id']}", headers=ADMIN)
    assert revoked.status_code == 200
    assert is_utc(revoked.json()["revoked_at"])
    again = client.delete(f"/admin/keys/{body['id']}", headers=ADMIN)
    assert again.status_code == 200 and again.json() == revoked.json()

    assert client.get("/v1/models", headers=bearer(secret)).status_code == 401
    chat = {"model": "smart-chat", "messages": [{"role": "user", "content": "hi"}]}
    response = client.post("/v1/chat/completions", json=chat, headers=bearer(secret))
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_api_key"


def test_revoking_an_unknown_key_is_404(client: TestClient) -> None:
    response = client.delete("/admin/keys/999", headers=ADMIN)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "key_not_found"
    for bad_id in ("abc", "0", str(2**63)):  # 2**63 overflowed SQLite's integer: was a 500
        assert client.delete(f"/admin/keys/{bad_id}", headers=ADMIN).status_code == 400
