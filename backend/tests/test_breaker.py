# ruff: noqa: F401, F811  (make_api and upstream are fixtures imported from test_routing)
import json
from collections.abc import Callable
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_routing import (
    BODY,
    COMPLETION,
    FALLBACK,
    PATH,
    PRIMARY,
    Upstream,
    _models,
    make_api,
    upstream,
)

from app.chat.breaker import Breaker
from app.db import make_engine
from app.usage.models import ChatRequest, DeploymentAttempt


class Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_opens_after_threshold_and_probes_after_cooldown() -> None:
    clock = Clock()
    breaker = Breaker(threshold=2, cooldown=10, clock=clock)
    breaker.failure("d")
    assert breaker.allow("d")
    breaker.failure("d")
    assert not breaker.allow("d")
    clock.now = 10
    assert breaker.allow("d")  # half-open: one probe
    assert not breaker.allow("d")  # others wait while it is out
    breaker.failure("d")  # the probe failed: open again, no second threshold
    clock.now = 19
    assert not breaker.allow("d")
    clock.now = 20
    assert breaker.allow("d")
    breaker.success("d")  # the probe worked: closed and the count starts over
    breaker.failure("d")
    assert breaker.allow("d")


def test_success_resets_the_consecutive_count() -> None:
    breaker = Breaker(threshold=2, cooldown=10, clock=Clock())
    breaker.failure("d")
    breaker.success("d")
    breaker.failure("d")
    assert breaker.allow("d")


def _ledger(db: Path) -> tuple[list[ChatRequest], list[DeploymentAttempt]]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            requests = session.scalars(select(ChatRequest).order_by(ChatRequest.started_at)).all()
            attempts = session.scalars(select(DeploymentAttempt).order_by(DeploymentAttempt.id))
            return list(requests), list(attempts)
    finally:
        engine.dispose()


def _fail_primary(upstream: Upstream, status: int) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["model"] == PRIMARY:
            return httpx.Response(status, json={"error": "upstream detail"})
        return httpx.Response(200, json=COMPLETION)

    upstream.reply = reply


def test_open_deployment_is_skipped_and_recorded(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    _fail_primary(upstream, 503)
    api = make_api()
    for _ in range(3):
        assert api.post(PATH, json=BODY).status_code == 200
    upstream.requests.clear()

    response = api.post(PATH, json=BODY)

    assert response.status_code == 200
    assert response.headers["X-Gateway-Deployment"] == "smart-chat-fallback"
    assert _models(upstream) == [FALLBACK]  # the open primary was not called
    skipped, won = _ledger(db)[1][-2:]
    assert (skipped.deployment_id, skipped.outcome, skipped.error_code) == (
        "smart-chat-primary",
        "skipped",
        "circuit_open",
    )
    assert (skipped.input_tokens, skipped.output_tokens) == (0, 0)
    assert won.outcome == "success"


def test_ineligible_failures_do_not_open_it(
    make_api: Callable[..., TestClient], upstream: Upstream
) -> None:
    _fail_primary(upstream, 400)
    api = make_api()
    for _ in range(4):
        assert api.post(PATH, json=BODY).status_code == 400
    assert _models(upstream) == [PRIMARY] * 4


def test_all_open_returns_503_and_finalizes(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    upstream.reply = lambda _: httpx.Response(503)
    api = make_api()
    for _ in range(3):
        assert api.post(PATH, json=BODY).status_code == 503
    upstream.requests.clear()

    response = api.post(PATH, json=BODY)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "circuit_open"
    assert upstream.requests == []
    requests, attempts = _ledger(db)
    assert (requests[-1].outcome, requests[-1].http_status, requests[-1].error_code) == (
        "error",
        503,
        "circuit_open",
    )
    assert [a.error_code for a in attempts[-2:]] == ["circuit_open", "circuit_open"]
