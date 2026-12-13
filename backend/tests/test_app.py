import asyncio
import json
import logging
import socket
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.types import Message, Receive, Scope, Send

from app.config import MAX_BODY_BYTES, Settings, load_serve_settings
from app.db import make_engine
from app.main import BodyLimit, create_app
from app.usage.models import ChatRequest, RejectionCounter

SETTINGS = Settings("upstream-test-key", "admin-test-token", Path("unused.db"))


def test_lifespan_opens_and_closes_upstream_client() -> None:
    app = create_app(SETTINGS)
    with TestClient(app):
        assert app.state.settings is SETTINGS
        assert not app.state.http.is_closed
    assert app.state.http.is_closed


@pytest.mark.parametrize("missing", ["KODIKROUTER_API_KEY", "GATEWAY_ADMIN_TOKEN"])
def test_serve_settings_name_the_missing_variable(
    missing: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    present = {"KODIKROUTER_API_KEY": "secret-upstream", "GATEWAY_ADMIN_TOKEN": "secret-admin"}
    for name in present:
        monkeypatch.delenv(name, raising=False)
    del present[missing]
    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in present.items()))

    with pytest.raises(RuntimeError, match=missing) as error:
        load_serve_settings(env_file)
    assert "secret-" not in str(error.value)


def test_settings_repr_hides_secrets() -> None:
    assert "upstream-test-key" not in repr(SETTINGS)
    assert "admin-test-token" not in repr(SETTINGS)


def test_unknown_path_is_404_envelope_with_request_id(client: TestClient) -> None:
    response = client.get("/v1/nope")
    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "message": "Not Found",
            "type": "invalid_request_error",
            "param": None,
            "code": None,
        }
    }
    assert len(response.headers["X-Request-ID"]) == 32


def test_validation_error_is_400_without_echoed_input(db: Path) -> None:
    app = create_app(Settings("k", "t", db))

    class Body(BaseModel):
        model_config = ConfigDict(extra="forbid")
        n: int

    @app.post("/probe")
    def probe(body: Body) -> None: ...

    with TestClient(app) as test_client:
        response = test_client.post("/probe", json={"n": "secret-input", "x": 1})
    error = response.json()["error"]
    assert response.status_code == 400
    assert (error["type"], error["code"], error["param"]) == (
        "invalid_request_error",
        "invalid_request_error",
        None,
    )
    assert "secret-input" not in response.text
    assert response.headers["X-Request-ID"]


def test_unhandled_error_is_500_envelope_with_request_id(db: Path) -> None:
    app = create_app(Settings("k", "t", db))

    @app.get("/boom")
    def boom() -> None:
        raise ValueError("secret-detail")

    with TestClient(app) as test_client:
        response = test_client.get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["type"] == "server_error"
    assert "secret-detail" not in response.text
    assert response.headers["X-Request-ID"]


def test_network_guard_blocks_non_loopback_and_allows_loopback() -> None:
    with pytest.raises(RuntimeError, match="Non-loopback"):
        socket.create_connection(("192.0.2.1", 9), timeout=1)
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(server.getsockname()):
            pass


def test_405_keeps_allow_header(db: Path, tmp_path: Path) -> None:
    app = create_app(Settings("k", "t", db), static_dir=tmp_path)

    @app.post("/probe")
    def probe() -> None: ...

    with TestClient(app) as test_client:
        response = test_client.get("/probe")
    assert response.status_code == 405
    assert response.headers["Allow"] == "POST"
    assert response.json()["error"]["message"] == "Method Not Allowed"


def test_unknown_field_name_is_not_echoed(db: Path) -> None:
    app = create_app(Settings("k", "t", db))

    class Body(BaseModel):
        model_config = ConfigDict(extra="forbid")
        n: int

    @app.post("/probe")
    def probe(body: Body) -> None: ...

    with TestClient(app) as test_client:
        response = test_client.post("/probe", json={"n": 1, "secret_field_name": 1})
    assert response.status_code == 400
    assert "secret_field_name" not in response.text
    assert "Extra inputs are not permitted" in response.json()["error"]["message"]


# --- total request-body limit (BodyLimit) ---

CHAT = "/v1/chat/completions"
TOO_LARGE = {"type": "invalid_request_error", "code": "request_too_large", "param": None}


def test_the_default_limit_is_8_mib() -> None:
    assert MAX_BODY_BYTES == 8 * 1024 * 1024


def _sent(scope_headers: list[tuple[bytes, bytes]], chunks: list[bytes], limit: int):  # type: ignore[no-untyped-def]
    """Run BodyLimit over a fake app that reads the whole body; report what happened."""
    log: dict[str, object] = {"app_ran": False, "reads": 0, "sent": []}
    queue: list[Message] = [
        {"type": "http.request", "body": c, "more_body": i < len(chunks) - 1}
        for i, c in enumerate(chunks)
    ]

    async def receive() -> Message:
        log["reads"] = int(log["reads"]) + 1  # type: ignore[call-overload]
        return queue.pop(0) if queue else {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent: list[Message] = log["sent"]  # type: ignore[assignment]
        sent.append(message)

    async def inner(scope: Scope, rx: Receive, tx: Send) -> None:
        log["app_ran"] = True
        while (message := await rx())["type"] == "http.request" and message.get("more_body"):
            pass
        # what FastAPI does when the body never completes: answer with its own error
        await tx({"type": "http.response.start", "status": 400, "headers": []})
        await tx({"type": "http.response.body", "body": b'{"error": {"from": "app"}}'})

    scope: Scope = {"type": "http", "headers": scope_headers, "method": "POST", "path": "/x"}
    asyncio.run(BodyLimit(inner, limit)(scope, receive, send))
    return log, scope


def _status(log: dict[str, object]) -> tuple[int, dict[bytes, bytes], dict[str, object]]:
    start, body = log["sent"][0], log["sent"][1]  # type: ignore[index]
    return start["status"], dict(start["headers"]), json.loads(body["body"])["error"]


def test_a_body_exactly_at_the_limit_passes_and_one_byte_more_does_not() -> None:
    log, _ = _sent([], [b"abcd", b"efgh"], 8)
    assert log["app_ran"] and _status(log)[0] == 400  # the fake app's own reply came through
    log, scope = _sent([], [b"abcd", b"efghi"], 8)
    status, headers, error = _status(log)
    assert status == 413 and headers[b"connection"] == b"close"
    assert {k: error[k] for k in TOO_LARGE} == TOO_LARGE
    assert scope["state"]["error_code"] == "request_too_large"


def test_an_oversized_declared_length_is_refused_before_the_body_is_read() -> None:
    log, _ = _sent([(b"content-length", b"9")], [b"abcdefghi"], 8)
    assert _status(log)[0] == 413
    assert log["reads"] == 0 and not log["app_ran"]
    log, _ = _sent([(b"content-length", b"8")], [b"abcdefgh"], 8)  # at the limit: not refused early
    assert log["app_ran"]


def test_chunked_input_without_a_length_stops_at_the_chunk_that_crosses_the_limit() -> None:
    log, _ = _sent([], [b"abc"] * 100, 8)  # no Content-Length: 100 chunks offered
    assert _status(log)[0] == 413
    assert log["reads"] == 3  # 3 + 3 + 3 > 8: nothing after the third chunk is read
    assert len(log["sent"]) == 2  # the app's own 400 was dropped


def test_actual_bytes_count_even_when_the_declared_length_lies() -> None:
    log, _ = _sent([(b"content-length", b"2")], [b"abcdef", b"ghijkl"], 8)
    assert _status(log)[0] == 413


def _app(db: Path, limit: int, requests: list[httpx.Request]) -> TestClient:
    def upstream(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        reply = {
            "id": "c1",
            "object": "chat.completion",
            "created": 1,
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": "Hi"},
                }
            ],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
        }
        return httpx.Response(200, json=reply)

    settings = Settings("k", "admin-test-token", db, max_body_bytes=limit)
    return TestClient(create_app(settings, httpx.MockTransport(upstream)))


def test_chat_and_admin_bodies_at_the_limit_work_and_above_it_get_413(
    db: Path, add_key: Callable[..., str]
) -> None:
    body = json.dumps({"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}]})
    raw = body.encode()
    key = {"Authorization": f"Bearer {add_key()}", "Content-Type": "application/json"}
    admin = {"Authorization": "Bearer admin-test-token", "Content-Type": "application/json"}
    named = json.dumps({"name": "k" * (len(raw) - len('{"name": ""}'))}).encode()
    assert len(named) == len(raw)
    seen: list[httpx.Request] = []
    with _app(db, len(raw), seen) as client:
        assert client.post(CHAT, content=raw, headers=key).status_code == 200
        assert client.post("/admin/keys", content=named, headers=admin).status_code == 201
        before = len(seen)
        for path, headers, payload in [
            (CHAT, key, raw + b" "),
            ("/admin/keys", admin, named + b" "),
        ]:
            response = client.post(path, content=payload, headers=headers)
            assert response.status_code == 413
            assert response.json()["error"]["code"] == "request_too_large"
            assert len(response.headers["X-Request-ID"]) == 32
        assert len(seen) == before  # nothing reached an upstream provider


def test_an_oversized_body_is_refused_before_authentication_and_is_logged(
    db: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.access")
    seen: list[httpx.Request] = []
    with _app(db, 10, seen) as client:  # no key, and not even valid JSON
        response = client.post(CHAT, content=b"x" * 11)
    assert response.status_code == 413  # not 401, and no JSON error from parsing
    assert seen == []
    (line,) = [r.getMessage() for r in caplog.records if r.name == "app.access"]
    assert line.startswith(response.headers["X-Request-ID"]) and " 413 " in line
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            assert session.scalars(select(ChatRequest)).all() == []  # counted, not stored
            (counter,) = session.scalars(select(RejectionCounter)).all()
            assert (counter.error_code, counter.count) == ("other", 1)
    finally:
        engine.dispose()
