import json
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Fault, Settings, load_serve_settings, parse_fault
from app.db import make_engine
from app.main import create_app
from app.usage.models import ChatRequest, DeploymentAttempt

PATH = "/v1/chat/completions"
BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "Hello"}]}
COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 1700000000,
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Hi!"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
}
PRIMARY, FALLBACK = "openai/gpt-4o-mini", "google/gemini-2.0-flash-001"
Reply = Callable[[httpx.Request], httpx.Response]


class Upstream:
    """Mock provider transport: records each request and answers with `reply`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.reply: Reply = lambda _: httpx.Response(200, json=COMPLETION)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.reply(request)


def _raise(error: type[httpx.TransportError]) -> Reply:
    def reply(request: httpx.Request) -> httpx.Response:
        raise error("upstream detail", request=request)

    return reply


def _status(code: int) -> Reply:
    return lambda _: httpx.Response(code, json={"error": "upstream detail"})


def _corrupt_gzip(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, headers={"Content-Encoding": "gzip"}, content=b"not gzip")


def _primary_fails(failure: Reply) -> Reply:
    def reply(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["model"] == PRIMARY:
            return failure(request)
        return httpx.Response(200, json=COMPLETION)

    return reply


def _models(upstream: Upstream) -> list[str]:
    return [json.loads(r.content)["model"] for r in upstream.requests]


def _rows(db: Path) -> tuple[ChatRequest, list[DeploymentAttempt]]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            (request,) = session.scalars(select(ChatRequest)).all()
            attempts = session.scalars(
                select(DeploymentAttempt).order_by(DeploymentAttempt.attempt_no)
            ).all()
            return request, list(attempts)
    finally:
        engine.dispose()


@pytest.fixture
def make_api(
    db: Path, upstream: Upstream, add_key: Callable[..., str]
) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def make(fault: Fault | None = None, key: bool = True) -> TestClient:
        settings = Settings("upstream-test-key", "admin-test-token", db, fault)
        headers = {"Authorization": f"Bearer {add_key()}"} if key else {}
        client = TestClient(create_app(settings, httpx.MockTransport(upstream)), headers=headers)
        clients.append(client.__enter__())
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.mark.parametrize(
    ("failure", "upstream_status", "code"),
    [
        (_raise(httpx.ReadTimeout), None, "upstream_timeout"),
        (_status(429), 429, "upstream_error"),
        (_status(502), 502, "upstream_error"),
        (_status(503), 503, "upstream_error"),
        (_status(504), 504, "upstream_error"),
    ],
)
def test_eligible_failure_falls_back(
    failure: Reply,
    upstream_status: int | None,
    code: str,
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    db: Path,
) -> None:
    upstream.reply = _primary_fails(failure)
    response = make_api().post(PATH, json=BODY)

    assert response.status_code == 200
    assert response.headers["X-Gateway-Deployment"] == "smart-chat-fallback"
    assert _models(upstream) == [PRIMARY, FALLBACK]
    assert json.loads(upstream.requests[1].content)["messages"] == BODY["messages"]
    request, (failed, won) = _rows(db)
    assert request.id == response.headers["X-Request-ID"]
    assert (request.outcome, request.http_status, request.deployment_id) == (
        "success",
        200,
        "smart-chat-fallback",
    )
    assert request.usage_complete is False  # the failed attempt reported no usage
    assert (failed.outcome, failed.upstream_status, failed.error_code, failed.injected) == (
        "error",
        upstream_status,
        code,
        False,
    )
    assert (failed.input_tokens, failed.cost, failed.usage_complete) == (None, None, False)
    assert (won.outcome, won.upstream_status, won.input_tokens, won.output_tokens) == (
        "success",
        200,
        3,
        2,
    )
    assert won.cost == Decimal("0.0000011")  # 3 × 0.10 + 2 × 0.40 per million, from the snapshot
    assert won.usage_complete is True


@pytest.mark.parametrize(
    ("failure", "status", "code", "upstream_status"),
    [
        (_status(400), 400, "upstream_error", 400),
        (_status(401), 502, "upstream_auth_failed", 401),
        (_status(402), 402, "upstream_error", 402),
        (_status(403), 502, "upstream_auth_failed", 403),
        (_status(404), 404, "upstream_error", 404),
        (_status(500), 500, "upstream_error", 500),
        (lambda _: httpx.Response(200, text="not json"), 502, "upstream_bad_response", None),
        (_corrupt_gzip, 502, "upstream_bad_response", None),
    ],
)
def test_ineligible_failure_does_not_fall_back(
    failure: Reply,
    status: int,
    code: str,
    upstream_status: int | None,
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    db: Path,
) -> None:
    upstream.reply = failure
    response = make_api().post(PATH, json=BODY)

    assert response.status_code == status
    error = response.json()["error"]
    assert (error["code"], error["type"]) == (code, "api_error")
    assert "upstream detail" not in response.text
    assert "X-Gateway-Deployment" not in response.headers
    assert _models(upstream) == [PRIMARY]
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.http_status, request.error_code) == ("error", status, code)
    assert request.deployment_id == "smart-chat-primary"
    assert (attempt.outcome, attempt.upstream_status, attempt.error_code) == (
        "error",
        upstream_status,
        code,
    )


@pytest.mark.parametrize("stream", [False, True])
def test_connection_failure_does_not_fall_back(
    stream: bool, make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    upstream.reply = _primary_fails(_raise(httpx.ConnectError))
    response = make_api().post(PATH, json={**BODY, "stream": stream})

    assert response.status_code == 502
    assert response.json()["error"]["code"] == "upstream_unavailable"
    assert _models(upstream) == [PRIMARY]  # the fallback is never contacted
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.http_status) == ("error", 502)
    assert (attempt.outcome, attempt.error_code) == ("error", "upstream_unavailable")


def test_connection_failures_still_open_the_breaker(
    make_api: Callable[..., TestClient], upstream: Upstream
) -> None:
    upstream.reply = _primary_fails(_raise(httpx.ConnectError))
    api = make_api()
    assert [api.post(PATH, json=BODY).status_code for _ in range(3)] == [502, 502, 502]
    upstream.requests.clear()

    response = api.post(PATH, json=BODY)

    assert response.headers["X-Gateway-Deployment"] == "smart-chat-fallback"
    assert _models(upstream) == [FALLBACK]  # the open primary was skipped, not called


def test_exhausted_deployments_return_the_last_mapped_error(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["model"] == PRIMARY:
            raise httpx.ReadTimeout("upstream detail", request=request)
        return httpx.Response(503)

    upstream.reply = reply
    response = make_api().post(PATH, json=BODY)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "upstream_error"
    assert _models(upstream) == [PRIMARY, FALLBACK]
    request, attempts = _rows(db)
    assert (request.outcome, request.http_status, request.deployment_id) == (
        "error",
        503,
        "smart-chat-fallback",
    )
    assert [(a.attempt_no, a.error_code) for a in attempts] == [
        (1, "upstream_timeout"),
        (2, "upstream_error"),
    ]


def test_injected_fault_on_primary_uses_fallback(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    response = make_api(Fault("smart-chat-primary", 503)).post(PATH, json=BODY)

    assert response.status_code == 200
    assert response.headers["X-Gateway-Deployment"] == "smart-chat-fallback"
    assert _models(upstream) == [FALLBACK]  # the injected attempt sent nothing
    request, (injected, won) = _rows(db)
    assert (request.outcome, request.http_status, request.usage_complete) == ("success", 200, True)
    assert (injected.injected, injected.upstream_status, injected.error_code) == (
        True,
        503,
        "upstream_error",
    )
    assert (injected.input_tokens, injected.output_tokens) == (0, 0)
    assert (injected.cost, injected.usage_complete) == (Decimal(0), True)
    assert (won.injected, won.cost) == (False, Decimal("0.0000011"))


def test_injected_timeout_on_last_deployment_is_504(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    upstream.reply = _primary_fails(_status(503))
    response = make_api(Fault("smart-chat-fallback", None)).post(PATH, json=BODY)

    assert response.status_code == 504
    assert response.json()["error"]["code"] == "upstream_timeout"
    assert _models(upstream) == [PRIMARY]
    request, (_, injected) = _rows(db)
    assert (request.outcome, request.error_code) == ("error", "upstream_timeout")
    assert (injected.injected, injected.upstream_status, injected.usage_complete) == (
        True,
        None,
        True,
    )


def test_rejections_are_recorded_without_attempts(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    unauthenticated = make_api(key=False).post(PATH, json=BODY)
    invalid = make_api().post(PATH, json=BODY | {"temperature": 9})
    unknown = make_api().post(PATH, json=BODY | {"model": "no-such-alias"})

    assert upstream.requests == []
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            rows = {r.id: r for r in session.scalars(select(ChatRequest))}
            assert session.scalars(select(DeploymentAttempt)).all() == []
    finally:
        engine.dispose()
    assert unauthenticated.status_code == 401  # counted, not stored: see test_rejection_counters
    assert unauthenticated.headers["X-Request-ID"] not in rows
    expected = [
        (invalid, 400, "invalid_request_error", None),
        (unknown, 404, "model_not_found", "no-such-alias"),
    ]
    for response, status, code, alias in expected:
        row = rows[response.headers["X-Request-ID"]]
        assert response.status_code == status
        assert (row.outcome, row.http_status, row.error_code, row.alias) == (
            "rejected",
            status,
            code,
            alias,
        )
        assert row.finished_at is not None and row.usage_complete is True
    assert rows[invalid.headers["X-Request-ID"]].key_id is not None
    assert rows[unknown.headers["X-Request-ID"]].key_id is not None


@pytest.mark.parametrize(
    ("value", "fault"),
    [
        ("", None),
        ("smart-chat-primary:503", Fault("smart-chat-primary", 503)),
        ("smart-chat-primary:timeout", Fault("smart-chat-primary", None)),
    ],
)
def test_fault_parses(value: str, fault: Fault | None) -> None:
    assert parse_fault(value) == fault


@pytest.mark.parametrize("value", ["smart-chat-primary:200", "smart-chat-primary:600", ":503", "x"])
def test_bad_fault_fails_startup_naming_the_variable(
    value: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("KODIKROUTER_API_KEY", "k")
    monkeypatch.setenv("GATEWAY_ADMIN_TOKEN", "t")
    monkeypatch.setenv("GATEWAY_FAULT", value)
    with pytest.raises(RuntimeError, match="GATEWAY_FAULT"):
        load_serve_settings(tmp_path / ".env")


def test_fault_on_unknown_deployment_fails_startup(db: Path) -> None:
    app = create_app(Settings("k", "t", db, Fault("no-such-deployment", 503)))
    with pytest.raises(RuntimeError, match="GATEWAY_FAULT"), TestClient(app):
        pass


def test_failing_attempt_record_still_finalizes_the_request(
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    upstream.reply = _primary_fails(_status(503))

    def broken(*_: object) -> None:
        raise RuntimeError("database is locked")

    monkeypatch.setattr("app.chat.router.record_attempt", broken)
    assert make_api().post(PATH, json=BODY).status_code == 500
    request, _ = _rows(db)
    assert (request.outcome, request.http_status, request.error_code) == (
        "error",
        500,
        "internal_error",
    )
    assert request.finished_at is not None


def _use_strategy(monkeypatch: pytest.MonkeyPatch, strategy: str) -> None:
    from app.chat.catalog import load_catalog

    catalog = load_catalog()
    models = [m.model_copy(update={"strategy": strategy}) for m in catalog.models]
    patched = catalog.model_copy(update={"models": models})
    monkeypatch.setattr("app.main.load_catalog", lambda: patched)


def test_ordered_is_the_default_strategy(
    make_api: Callable[..., TestClient], upstream: Upstream
) -> None:
    client = make_api()
    client.post(PATH, json=BODY)
    client.post(PATH, json=BODY)
    assert _models(upstream) == [PRIMARY, PRIMARY]


def test_cheapest_tries_the_lowest_priced_deployment_first(
    make_api: Callable[..., TestClient], upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_strategy(monkeypatch, "cheapest")
    assert make_api().post(PATH, json=BODY).status_code == 200
    assert _models(upstream) == [FALLBACK]


def test_round_robin_rotates_the_first_deployment(
    make_api: Callable[..., TestClient], upstream: Upstream, monkeypatch: pytest.MonkeyPatch
) -> None:
    _use_strategy(monkeypatch, "round-robin")
    client = make_api()
    for _ in range(3):
        assert client.post(PATH, json=BODY).status_code == 200
    assert _models(upstream) == [PRIMARY, FALLBACK, PRIMARY]


@pytest.mark.parametrize("strategy", ["cheapest", "round-robin"])
def test_each_deployment_is_tried_at_most_once(
    strategy: str,
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_strategy(monkeypatch, strategy)
    upstream.reply = _status(503)
    assert make_api().post(PATH, json=BODY).status_code == 503
    assert sorted(_models(upstream)) == sorted([PRIMARY, FALLBACK])
