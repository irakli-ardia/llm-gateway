import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_chat import BODY, COMPLETION

from app.config import Settings
from app.db import make_engine
from app.errors import GatewayError
from app.keys.auth import require_gateway_key
from app.keys.throttle import MAX_FAILURES
from app.main import create_app
from app.usage.ledger import REJECTION_CODES, count_rejection
from app.usage.models import ChatRequest, RejectionCounter

PATH = "/v1/chat/completions"
ADMIN = {"Authorization": "Bearer admin-test-token"}


@pytest.fixture
def api(db: Path) -> Iterator[TestClient]:
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=COMPLETION))
    settings = Settings("upstream-test-key", "admin-test-token", db)
    with TestClient(create_app(settings, transport)) as c:
        yield c


def _auth(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def new_key(api: TestClient, **limits: Any) -> dict[str, str]:
    response = api.post("/admin/keys", json={"name": "k", **limits}, headers=ADMIN)
    assert response.status_code == 201
    return _auth(response.json()["secret"])


def counters(db: Path) -> dict[str, int]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            return {r.error_code: r.count for r in session.scalars(select(RejectionCounter))}
    finally:
        engine.dispose()


def request_rows(db: Path) -> list[ChatRequest]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            return list(session.scalars(select(ChatRequest)))
    finally:
        engine.dispose()


def test_unauthenticated_rejections_are_counted_not_stored(
    api: TestClient, db: Path, add_key: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.access")
    revoked = add_key(revoked=True)
    for headers in ({}, _auth("gw_not-a-key"), _auth(revoked)):
        assert api.post(PATH, json=BODY, headers=headers).status_code == 401
    assert counters(db) == {"invalid_api_key": 3}
    assert request_rows(db) == []
    for _ in range(MAX_FAILURES - 3):  # fill the throttle window with wrong keys
        assert api.post(PATH, json=BODY, headers=_auth("gw_not-a-key")).status_code == 401
    assert counters(db) == {"invalid_api_key": MAX_FAILURES}
    for n in (1, 2):  # the throttle's own 429 moves its counter by exactly one per request
        assert api.post(PATH, json=BODY, headers=_auth("gw_not-a-key")).status_code == 429
        assert counters(db) == {"invalid_api_key": MAX_FAILURES, "too_many_failed_attempts": n}
    assert request_rows(db) == []
    lines = [r.getMessage() for r in caplog.records if r.name == "app.access"]
    assert len(lines) == MAX_FAILURES + 2  # one sanitized line per request, counted or not


def test_malformed_json_with_a_valid_key_is_counted(api: TestClient, db: Path) -> None:
    """Classified by "authentication not established": FastAPI parses the body before it runs
    the key dependency, so the key was never checked when the JSON is rejected."""
    headers = new_key(api) | {"Content-Type": "application/json"}
    assert api.post(PATH, content=b"{not json", headers=headers).status_code == 400
    assert counters(db) == {"invalid_request_error": 1}
    assert request_rows(db) == []


def test_authenticated_rejections_still_store_one_row_and_move_no_counter(
    api: TestClient, db: Path
) -> None:
    plain = new_key(api)
    capped = new_key(api, budget="0.0000001")
    limited = new_key(api, rate_limit_per_minute=1)
    api.post(PATH, json=BODY, headers=limited)  # uses the one allowed call
    responses = [
        api.post(PATH, json=BODY | {"temperature": 9}, headers=plain),  # schema 400
        api.post(PATH, json=BODY | {"model": "no-such-alias"}, headers=plain),  # 404
        api.post(PATH, json=BODY, headers=limited),  # rate-limit 429
        api.post(PATH, json=BODY, headers=capped),  # max_tokens_required 400
        api.post(PATH, json=BODY | {"max_tokens": 1000}, headers=capped),  # budget 429
    ]
    assert [r.status_code for r in responses] == [400, 404, 429, 400, 429]
    rows = {r.id: r for r in request_rows(db)}
    for response in responses:
        row = rows[response.headers["X-Request-ID"]]
        assert (row.outcome, row.key_id is not None) == ("rejected", True)
    assert counters(db) == {}


def test_only_require_gateway_key_sets_authenticated(api: TestClient, add_key: Any) -> None:
    def run(authorization: str | None) -> tuple[Request, bool]:
        raw = [(b"authorization", authorization.encode())] if authorization else []
        scope = {"type": "http", "headers": raw, "app": api.app, "client": ("9.9.9.9", 1)}
        request = Request(scope)
        try:
            require_gateway_key(request)
            return request, True
        except GatewayError:
            return request, False

    request, accepted = run(f"Bearer {add_key()}")
    assert accepted and request.state.authenticated is True
    for header in (f"Bearer {add_key(revoked=True)}", "Bearer gw_not-a-key", "Basic x", None):
        request, accepted = run(header)
        assert not accepted and not hasattr(request.state, "authenticated")


def test_ten_thousand_distinct_rejections_keep_four_rows_at_most(
    api: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    keys: list[object] = []

    def spy(engine: Any, code: Any) -> None:
        keys.append(code)
        count_rejection(engine, code)

    monkeypatch.setattr("app.main.count_rejection", spy)
    for i in range(10_000):
        api.post(PATH, json=BODY, headers=_auth(f"gw_{i}"))
    stored = counters(db)
    assert len(stored) <= 4 and set(stored) <= REJECTION_CODES
    assert sum(stored.values()) == 10_000 and request_rows(db) == []
    assert set(keys) <= REJECTION_CODES | {None}  # no client string ever reaches a counter key
