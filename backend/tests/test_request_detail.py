import json
import logging
from collections.abc import Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_admin_requests import DAY, seed

from app.config import Fault, Settings
from app.db import make_engine
from app.main import create_app
from app.usage.detail import request_detail
from app.usage.models import DeploymentAttempt

PATH = "/v1/chat/completions"
ADMIN = {"Authorization": "Bearer admin-test-token"}
PROMPT, OUTPUT = "prompt-zebra-4711", "output-quokka-9302"  # must never reach a log line
PRIMARY = "openai/gpt-4o-mini"
Reply = Callable[[httpx.Request], httpx.Response]


def completion(usage: dict[str, int] | None) -> dict[str, Any]:
    message = {"role": "assistant", "content": OUTPUT}
    body: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
    }
    return body | ({"usage": usage} if usage else {})


def sse(usage: dict[str, int]) -> bytes:
    head = {"id": "c1", "object": "chat.completion.chunk", "created": 1}
    chunk = {"index": 0, "delta": {"content": OUTPUT}, "finish_reason": None}
    frames = [head | {"choices": [chunk]}, head | {"choices": [], "usage": usage}]
    return b"".join(f"data: {json.dumps(f)}\n\n".encode() for f in frames) + b"data: [DONE]\n\n"


# One input token on the fallback: 0.10 / 1M = 1E-7, a sub-cent cost str() writes in exponent form.
TINY = {"prompt_tokens": 1, "completion_tokens": 0, "total_tokens": 1}
USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}


def answer(usage: dict[str, int] | None) -> Reply:
    def reply(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content).get("stream"):
            headers = {"Content-Type": "text/event-stream"}
            return httpx.Response(200, headers=headers, content=sse(usage or USAGE))
        return httpx.Response(200, json=completion(usage))

    return reply


OK = answer(USAGE)


def primary_503(rest: Reply) -> Reply:
    def reply(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["model"] == PRIMARY:
            return httpx.Response(503, json={"error": "upstream detail"})
        return rest(request)

    return reply


@pytest.fixture
def make_api(db: Path) -> Iterator[Callable[..., TestClient]]:
    clients: list[TestClient] = []

    def make(reply: Reply = OK, fault: Fault | None = None) -> TestClient:
        settings = Settings("upstream-test-key", "admin-test-token", db, fault)
        client = TestClient(create_app(settings, httpx.MockTransport(reply)))
        clients.append(client.__enter__())
        return client

    yield make
    for client in clients:
        client.__exit__(None, None, None)


def new_secret(client: TestClient) -> str:
    response = client.post("/admin/keys", json={"name": "ops"}, headers=ADMIN)
    assert response.status_code == 201
    secret: str = response.json()["secret"]
    return secret


def chat(client: TestClient, secret: str, stream: bool = False) -> tuple[int, str, str]:
    """Return (status, request ID, body text)."""
    body = {"model": "smart-chat", "messages": [{"role": "user", "content": PROMPT}]}
    headers = {"Authorization": f"Bearer {secret}"}
    response = client.post(PATH, json=body | {"stream": stream}, headers=headers)
    return response.status_code, response.headers["X-Request-ID"], response.text


def detail(client: TestClient, request_id: str) -> dict[str, Any]:
    found = client.get(f"/admin/requests/{request_id}", headers=ADMIN)
    assert found.status_code == 200
    body: dict[str, Any] = found.json()
    return body


def stored_cost(db: Path, request_id: str) -> Decimal:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            costs = session.scalars(
                select(DeploymentAttempt.cost).where(DeploymentAttempt.request_id == request_id)
            )
            return sum((c for c in costs if c is not None), Decimal(0))
    finally:
        engine.dispose()


def test_injected_failure_then_fallback(make_api: Callable[..., TestClient], db: Path) -> None:
    client = make_api(answer(TINY), Fault("smart-chat-primary", 503))
    status, rid, _ = chat(client, new_secret(client))
    assert status == 200
    body = detail(client, rid)
    first, second = body["attempts"]
    assert (first["deployment_id"], first["upstream_status"], first["injected"]) == (
        "smart-chat-primary",
        503,
        True,
    )
    assert (second["deployment_id"], second["outcome"]) == ("smart-chat-fallback", "success")
    assert (body["deployment_id"], body["provider"]) == ("smart-chat-fallback", "kodikrouter")
    assert (body["outcome"], body["http_status"], body["usage_complete"]) == ("success", 200, True)
    assert (body["input_tokens"], body["output_tokens"], body["currency"]) == (1, 0, "USD")
    assert body["cost"] == "0.0000001"  # plain notation, never "1E-7"
    assert Decimal(body["cost"]) == stored_cost(db, body["id"])
    assert body["started_at"].endswith("Z") and body["finished_at"].endswith("Z")


def test_request_cost_keeps_every_digit_beyond_28_and_unknown_stays_null(db: Path) -> None:
    big, tiny = Decimal("0.1"), Decimal("0." + "0" * 29 + "1")  # the sum needs 30 digits
    seed(db, [
        {"id": "x", "started_at": DAY, "outcome": "success", "usage_complete": False,
         "attempts": [("p1", "success", 1, big), ("p1", "error", None, None),
                      ("p2", "success", 1, tiny)]},
        {"id": "u", "started_at": DAY, "outcome": "error", "usage_complete": False,
         "attempts": [("p1", "error", None, None)]},
    ])  # fmt: skip
    engine = make_engine(db)
    try:
        known, unknown = request_detail(engine, "x"), request_detail(engine, "u")
    finally:
        engine.dispose()
    assert known is not None and unknown is not None
    assert known["cost"] == Decimal("0.100000000000000000000000000001")
    assert unknown["cost"] is None


def test_fallback_without_usage_is_partial(make_api: Callable[..., TestClient]) -> None:
    client = make_api(answer(None), Fault("smart-chat-primary", 503))
    body = detail(client, chat(client, new_secret(client))[1])
    assert body["usage_complete"] is False
    # Only the injected attempt is known (zero usage); the fallback's unknown usage is not zero.
    assert (body["input_tokens"], body["output_tokens"]) == (0, 0)
    assert Decimal(body["cost"]) == 0
    assert [a["cost"] for a in body["attempts"]][1] is None


def test_no_known_usage_gives_null_totals(make_api: Callable[..., TestClient]) -> None:
    client = make_api(primary_503(answer(None)))
    body = detail(client, chat(client, new_secret(client))[1])
    assert len(body["attempts"]) == 2 and body["usage_complete"] is False
    assert (body["input_tokens"], body["output_tokens"], body["cost"]) == (None, None, None)
    assert body["currency"] == "USD"


def test_streamed_call_is_finished_after_done(make_api: Callable[..., TestClient]) -> None:
    client = make_api()
    status, rid, text = chat(client, new_secret(client), stream=True)
    assert status == 200 and text.endswith("data: [DONE]\n\n")
    body = detail(client, rid)
    assert (body["stream"], body["outcome"], body["usage_complete"]) == (True, "success", True)
    assert body["finished_at"] is not None and len(body["attempts"]) == 1
    assert (body["input_tokens"], body["output_tokens"]) == (3, 2)


def test_rejected_call_has_no_attempts(make_api: Callable[..., TestClient]) -> None:
    client = make_api()
    headers = {"Authorization": f"Bearer {new_secret(client)}"}
    bad = {"model": "smart-chat", "messages": [{"role": "user", "content": "x"}], "temperature": 9}
    rid = client.post(PATH, json=bad, headers=headers).headers["X-Request-ID"]
    body = detail(client, rid)
    assert (body["outcome"], body["http_status"], body["error_code"]) == (
        "rejected",
        400,
        "invalid_request_error",
    )
    assert body["attempts"] == []
    assert (body["provider"], body["currency"], body["cost"], body["input_tokens"]) == (
        None,
        None,
        None,
        None,
    )


def test_unknown_request_is_404(make_api: Callable[..., TestClient]) -> None:
    response = make_api().get("/admin/requests/nope", headers=ADMIN)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "request_not_found"


def test_detail_needs_the_admin_token(make_api: Callable[..., TestClient]) -> None:
    client = make_api()
    secret = new_secret(client)
    rid = chat(client, secret)[1]
    for headers in ({}, {"Authorization": f"Bearer {secret}"}, {"Authorization": "Bearer x"}):
        response = client.get(f"/admin/requests/{rid}", headers=headers)
        assert response.status_code == 401
        assert response.json()["error"]["code"] == "invalid_admin_token"


def test_acceptance_flow_logs_no_secrets(
    make_api: Callable[..., TestClient], db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    client = make_api(primary_503(answer(USAGE)))  # a fallback, so the router logs a warning
    secret = new_secret(client)
    for stream in (False, True):
        status, rid, text = chat(client, secret, stream)
        assert status == 200 and OUTPUT in text
        body = detail(client, rid)
        assert body["outcome"] == "success" and len(body["attempts"]) == 2
        assert Decimal(body["cost"]) == stored_cost(db, body["id"]) == Decimal("0.0000011")
    key_id = client.get("/admin/keys", headers=ADMIN).json()["data"][0]["id"]
    assert client.delete(f"/admin/keys/{key_id}", headers=ADMIN).status_code == 200
    assert chat(client, secret)[0] == 401
    assert caplog.records  # the check below is not vacuous
    for value in (secret, "admin-test-token", "upstream-test-key", PROMPT, OUTPUT):
        assert value not in caplog.text
