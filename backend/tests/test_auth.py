from collections.abc import Callable
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import load_serve_settings
from app.db import make_engine
from app.errors import GatewayError
from app.keys.auth import key_digest
from app.keys.models import GatewayKey
from app.keys.throttle import MAX_FAILURES, WINDOW_SECONDS, FailureThrottle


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


BAD = {"Authorization": "Bearer gw_wrong"}


def test_sixth_failure_in_a_minute_is_429_with_retry_after(client: TestClient) -> None:
    for _ in range(5):
        assert client.get("/v1/models", headers=BAD).status_code == 401
    response = client.get("/v1/models", headers=BAD)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "too_many_failed_attempts"
    assert 1 <= int(response.headers["Retry-After"]) <= 60
    assert len(response.headers["X-Request-ID"]) == 32


def test_admin_failures_share_the_bucket(client: TestClient) -> None:
    for _ in range(5):
        assert client.get("/admin/keys", headers=BAD).status_code == 401
    assert client.get("/v1/models", headers=BAD).status_code == 429


def test_successes_never_count(client: TestClient, add_key: Callable[..., str]) -> None:
    good = {"Authorization": f"Bearer {add_key()}"}
    for _ in range(20):
        assert client.get("/v1/models", headers=good).status_code == 200
    assert client.get("/v1/models", headers=BAD).status_code == 401


def test_valid_credentials_pass_from_a_locked_address(
    client: TestClient, add_key: Callable[..., str]
) -> None:
    for _ in range(MAX_FAILURES):
        assert client.get("/v1/models", headers=BAD).status_code == 401
    assert client.get("/v1/models", headers=BAD).status_code == 429
    good = {"Authorization": f"Bearer {add_key()}"}
    admin = {"Authorization": "Bearer admin-test-token"}
    # two clients behind one address: the valid one is served, the invalid one stays refused
    assert client.get("/v1/models", headers=good).status_code == 200
    assert client.get("/admin/keys", headers=admin).status_code == 200
    response = client.get("/admin/keys", headers=BAD)
    assert response.status_code == 429
    assert "Retry-After" in response.headers
    # valid credentials were not counted: the bucket still holds exactly MAX_FAILURES entries
    (bucket,) = client.app.state.auth_throttle._failures.values()  # type: ignore[attr-defined]
    assert len(bucket) == MAX_FAILURES


def test_locked_address_evaluates_wrong_credentials_again_after_the_window(
    client: TestClient,
) -> None:
    now = [0.0]
    client.app.state.auth_throttle = FailureThrottle(clock=lambda: now[0])  # type: ignore[attr-defined]
    for _ in range(MAX_FAILURES):
        client.get("/v1/models", headers=BAD)
    assert client.get("/v1/models", headers=BAD).status_code == 429
    now[0] = WINDOW_SECONDS
    assert client.get("/v1/models", headers=BAD).status_code == 401


def test_window_expires_and_other_ips_are_unaffected() -> None:
    now = [0.0]
    throttle = FailureThrottle(clock=lambda: now[0])
    for _ in range(MAX_FAILURES):
        throttle.record_failure("1.1.1.1")
    with pytest.raises(GatewayError) as blocked:
        throttle.check("1.1.1.1")
    assert blocked.value.status == 429
    throttle.check("2.2.2.2")
    now[0] = WINDOW_SECONDS
    throttle.check("1.1.1.1")


def test_retry_after_is_the_full_window_when_just_blocked() -> None:
    throttle = FailureThrottle(clock=lambda: 0.0)  # zero elapsed: the case that gave 61
    for _ in range(MAX_FAILURES):
        throttle.record_failure("1.1.1.1")
    with pytest.raises(GatewayError) as blocked:
        throttle.check("1.1.1.1")
    assert blocked.value.headers == {"Retry-After": "60"}


def test_expired_buckets_are_pruned_and_active_ones_keep_their_failures() -> None:
    now = [0.0]
    throttle = FailureThrottle(clock=lambda: now[0])
    throttle.record_failure("gone")  # never returns
    now[0] = 30.0
    for _ in range(MAX_FAILURES):
        throttle.record_failure("active")
    now[0] = WINDOW_SECONDS + 1  # "gone" is expired, "active" (at 30.0) is not
    throttle.record_failure("other")
    assert set(throttle._failures) == {"active", "other"}
    assert len(throttle._failures["active"]) == MAX_FAILURES
    with pytest.raises(GatewayError):
        throttle.check("active")


def test_forwarded_for_is_ignored(client: TestClient) -> None:
    for i in range(5):
        client.get("/v1/models", headers={**BAD, "X-Forwarded-For": f"9.9.9.{i}"})
    spoofed = {**BAD, "X-Forwarded-For": "8.8.8.8"}
    assert client.get("/v1/models", headers=spoofed).status_code == 429


def test_short_admin_token_fails_startup_without_echoing_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KODIKROUTER_API_KEY", "k")
    monkeypatch.setenv("GATEWAY_ADMIN_TOKEN", "short-secret-token")
    with pytest.raises(RuntimeError, match="at least 32") as error:
        load_serve_settings(tmp_path / ".env")
    assert "short-secret-token" not in str(error.value)
    monkeypatch.setenv("GATEWAY_ADMIN_TOKEN", "x" * 32)
    assert load_serve_settings(tmp_path / ".env").admin_token == "x" * 32
