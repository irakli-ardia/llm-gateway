import asyncio
import json
import socket
import threading
import time
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from conftest import TEST_CATALOG
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Send

from app.chat.catalog import load_catalog
from app.chat.router import Call, stream
from app.chat.schemas import ChatRequest as ChatRequestBody
from app.chat.schemas import Chunk
from app.chat.stream import Relay, RelayResponse
from app.config import Settings
from app.db import make_engine
from app.keys.models import utcnow
from app.main import create_app
from app.providers.kodikrouter import KodikRouter
from app.usage.ledger import start_request
from app.usage.models import ChatRequest, DeploymentAttempt

PATH = "/v1/chat/completions"
BODY = {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}], "stream": True}
PRIMARY = "openai/gpt-4o-mini"
USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}


def _chunk(content: str) -> bytes:
    choice = {"index": 0, "delta": {"content": content}, "finish_reason": None}
    body = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "choices": [choice]}
    return f"data: {json.dumps(body)}\n\n".encode()


USAGE_CHUNK = (
    "data: "
    + json.dumps(
        {"id": "c1", "object": "chat.completion.chunk", "created": 1, "choices": [], "usage": USAGE}
    )
    + "\n\n"
).encode()
DONE = b"data: [DONE]\n\n"
OK = [_chunk("Hel"), _chunk("lo"), USAGE_CHUNK, DONE]


class Body(httpx.AsyncByteStream):
    """An upstream SSE body that records when httpx closes it."""

    def __init__(self, pieces: list[bytes], upstream: "Upstream") -> None:
        self.pieces, self.upstream = pieces, upstream

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self.pieces:
            yield piece
        if self.upstream.hang:  # stay open until the relay closes the response
            await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.upstream.closed += 1


class Upstream:
    """Streams `pieces` (or a non-200 status) per upstream model; counts closed bodies."""

    def __init__(self) -> None:
        self.models: list[str] = []
        self.closed = 0
        self.hang = False
        self.headers: dict[str, str] = {}
        self.replies: dict[str, list[bytes] | int] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        self.models.append(model)
        reply = self.replies.get(model, OK)
        if isinstance(reply, int):
            return httpx.Response(reply, json={"error": "upstream detail"})
        return httpx.Response(200, headers=self.headers, stream=Body(reply, self))


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def api(db: Path, upstream: Upstream, add_key: Callable[..., str]) -> Iterator[TestClient]:
    app = create_app(
        Settings("upstream-test-key", "admin-test-token", db), httpx.MockTransport(upstream)
    )
    with TestClient(app, headers={"Authorization": f"Bearer {add_key()}"}) as client:
        yield client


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


def _events(text: str) -> list[Any]:
    data = [line.removeprefix("data: ") for line in text.split("\n\n") if line]
    return [d if d == "[DONE]" else json.loads(d) for d in data]


def test_stream_relays_chunks_with_alias_and_records_usage(
    api: TestClient, upstream: Upstream, db: Path
) -> None:
    response = api.post(PATH, json=BODY)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["Cache-Control"] == "no-cache"
    assert response.headers["X-Gateway-Deployment"] == "smart-chat-primary"
    *chunks, done = _events(response.text)
    assert done == "[DONE]"
    assert [c["choices"][0]["delta"]["content"] for c in chunks] == ["Hel", "lo"]
    assert {c["model"] for c in chunks} == {"smart-chat"}
    assert all("usage" not in c for c in chunks)  # collected, not forwarded unasked
    request, (attempt,) = _rows(db)
    assert (request.id, request.outcome, request.http_status, request.stream) == (
        response.headers["X-Request-ID"],
        "success",
        200,
        True,
    )
    assert (attempt.outcome, attempt.input_tokens, attempt.output_tokens) == ("success", 3, 2)
    assert attempt.cost == Decimal("0.00000165")  # 3 × 0.15 + 2 × 0.60 per million
    assert request.usage_complete is True
    assert upstream.closed == 1


def test_include_usage_forwards_the_usage_chunk(api: TestClient) -> None:
    body = BODY | {"stream_options": {"include_usage": True}}
    *chunks, _ = _events(api.post(PATH, json=body).text)
    assert [c["usage"] for c in chunks] == [None, None, USAGE]
    assert chunks[-1]["choices"] == []


@pytest.mark.parametrize(
    "failure",
    [
        503,
        429,
        502,
        504,
        [b'data: {"error": {"code": 503, "message": "upstream detail"}}\n\n'],
    ],
)
def test_failure_before_first_chunk_falls_back(
    failure: list[bytes] | int, api: TestClient, upstream: Upstream, db: Path
) -> None:
    upstream.replies[PRIMARY] = failure
    response = api.post(PATH, json=BODY)

    assert response.headers["X-Gateway-Deployment"] == "smart-chat-fallback"
    assert _events(response.text)[-1] == "[DONE]"
    assert "upstream detail" not in response.text
    request, (failed, won) = _rows(db)
    assert (request.outcome, request.deployment_id) == ("success", "smart-chat-fallback")
    assert (failed.outcome, won.outcome) == ("error", "success")


@pytest.mark.parametrize(
    ("failure", "status", "code"),
    [
        (400, 400, "upstream_error"),
        (401, 502, "upstream_auth_failed"),
        ([b"data: not json\n\n"], 502, "upstream_bad_response"),
        ([DONE], 502, "upstream_bad_response"),  # nothing to relay
        ([b": keepalive\n\n"], 502, "upstream_unavailable"),  # EOF before the first chunk
    ],
)
def test_ineligible_failure_before_first_chunk_is_a_json_error(
    failure: list[bytes] | int, status: int, code: str, api: TestClient, upstream: Upstream
) -> None:
    upstream.replies[PRIMARY] = failure
    response = api.post(PATH, json=BODY)

    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "X-Gateway-Deployment" not in response.headers
    assert upstream.models == [PRIMARY]


def test_mid_stream_failure_keeps_partial_text_and_sends_one_error_frame(
    api: TestClient, upstream: Upstream, db: Path
) -> None:
    error = b'data: {"error": {"code": 503, "message": "upstream detail"}}\n\n'
    upstream.replies[PRIMARY] = [_chunk("Hel"), error]
    response = api.post(PATH, json=BODY)

    assert response.status_code == 200
    first, frame = _events(response.text)  # no [DONE], no fallback
    assert first["choices"][0]["delta"]["content"] == "Hel"
    assert frame["error"]["code"] == "upstream_error"
    assert "upstream detail" not in response.text
    assert upstream.models == [PRIMARY]
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.http_status, request.error_code) == (
        "error",
        200,
        "upstream_error",
    )
    assert (attempt.outcome, attempt.upstream_status, attempt.input_tokens) == ("error", 503, None)
    assert request.usage_complete is False


def test_decoding_failure_after_first_chunk_is_an_error_frame(
    api: TestClient, upstream: Upstream, db: Path
) -> None:
    gzip = zlib.compressobj(wbits=31)
    first = gzip.compress(_chunk("Hel")) + gzip.flush(zlib.Z_SYNC_FLUSH)
    upstream.headers = {"Content-Encoding": "gzip"}
    upstream.replies[PRIMARY] = [first, b"corrupt gzip data"]
    response = api.post(PATH, json=BODY)

    assert response.status_code == 200
    first_event, frame = _events(response.text)  # no [DONE], no fallback
    assert first_event["choices"][0]["delta"]["content"] == "Hel"
    assert frame["error"]["code"] == "upstream_bad_response"
    assert upstream.models == [PRIMARY]
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.error_code) == ("error", "upstream_bad_response")
    assert (attempt.outcome, attempt.error_code) == ("error", "upstream_bad_response")


def _scope(key: str) -> dict[str, Any]:
    headers = [(b"content-type", b"application/json"), (b"authorization", f"Bearer {key}".encode())]
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.4"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": PATH,
        "raw_path": PATH.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 80),
    }


def _client(fail_on: str) -> tuple[Receive, Send, list[Message]]:
    """An ASGI client that goes away (its send fails) when `fail_on` is sent."""
    sent: list[Message] = []
    pending = [{"type": "http.request", "body": json.dumps(BODY).encode(), "more_body": False}]

    async def receive() -> Message:
        if pending:
            return pending.pop()
        return {"type": "http.disconnect"}

    async def send(message: Message) -> None:
        sent.append(message)
        if message["type"] == fail_on:
            raise OSError("client went away")

    return receive, send, sent


def _assert_cancelled(db: Path, sent: list[Message]) -> None:
    assert not any(b"[DONE]" in m.get("body", b"") for m in sent)
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.http_status, attempt.outcome) == (
        "cancelled",
        200,
        "cancelled",
    )
    assert request.finished_at is not None


def test_disconnect_mid_stream_closes_upstream_and_finalizes_cancelled(
    db: Path, upstream: Upstream, add_key: Callable[..., str]
) -> None:
    upstream.replies[PRIMARY] = [_chunk("Hel"), _chunk("lo"), DONE]
    app = create_app(
        Settings("upstream-test-key", "admin-test-token", db), httpx.MockTransport(upstream)
    )
    receive, send, sent = _client("http.response.body")

    async def run() -> None:
        async with app.router.lifespan_context(app):
            with pytest.raises(OSError):  # the middleware's send is the one that failed
                await app(_scope(add_key()) | {"app": app}, receive, send)
            assert upstream.closed == 1  # by the relay, not by the end of the event loop

    asyncio.run(run())
    _assert_cancelled(db, sent)


def test_disconnect_before_first_body_iteration_still_finalizes(
    db: Path, upstream: Upstream
) -> None:
    receive, send, sent = _client("http.response.start")

    async def run() -> None:
        engine = make_engine(db)
        start_request(engine, "r1", None, "smart-chat", True)
        call = Call(engine, "r1", time.monotonic(), None)
        request = ChatRequestBody.model_validate(BODY)
        async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as client:
            providers = {"kodikrouter": KodikRouter(client, "upstream-test-key")}
            relay = await stream(request, load_catalog(TEST_CATALOG), providers, call)
            with pytest.raises(ClientDisconnect):  # raised before the body is iterated
                await RelayResponse(relay)(_scope("unused"), receive, send)
            assert upstream.closed == 1  # by the relay, not by the end of the event loop
        engine.dispose()

    asyncio.run(run())
    _assert_cancelled(db, sent)


def test_raising_upstream_close_still_finalizes_once(db: Path) -> None:
    first = Chunk(id="c1", object="chat.completion.chunk", created=1, choices=[])

    async def upstream() -> AsyncIterator[Chunk]:
        try:
            yield first
        finally:
            raise RuntimeError("close failed")

    async def run() -> None:
        engine = make_engine(db)
        start_request(engine, "r1", None, "smart-chat", True)
        call = Call(engine, "r1", time.monotonic(), None)
        now = utcnow()
        attempt = DeploymentAttempt(
            request_id="r1",
            attempt_no=1,
            provider="kodikrouter",
            deployment_id="smart-chat-primary",
            upstream_model=PRIMARY,
            input_price_per_1m=Decimal("1"),
            output_price_per_1m=Decimal("1"),
            currency="USD",
            started_at=now,
            finished_at=now,
            latency_ms=0,
            injected=False,
        )
        gen = upstream()
        await anext(gen)
        relay = Relay(
            call,
            ChatRequestBody.model_validate(BODY),
            "smart-chat-primary",
            attempt,
            0.0,
            gen,
            first,
        )
        await relay.close("cancelled")
        await relay.close("success")  # a second close does nothing
        engine.dispose()

    asyncio.run(run())
    request, _ = _rows(db)
    assert (request.outcome, request.finished_at is not None) == ("cancelled", True)


@contextmanager
def _serve(app: FastAPI) -> Iterator[str]:
    """Run `app` on a loopback uvicorn server, so disconnects take uvicorn's real path."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.01)
    try:
        yield f"http://127.0.0.1:{sock.getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)
        sock.close()


def test_client_disconnect_under_uvicorn_closes_upstream_and_finalizes_cancelled(
    db: Path, upstream: Upstream, add_key: Callable[..., str]
) -> None:
    upstream.replies[PRIMARY] = [_chunk("Hel")]
    upstream.hang = True
    app = create_app(
        Settings("upstream-test-key", "admin-test-token", db), httpx.MockTransport(upstream)
    )
    headers = {"Authorization": f"Bearer {add_key()}"}
    with _serve(app) as url, httpx.Client(base_url=url, headers=headers) as client:
        with client.stream("POST", PATH, json=BODY) as response:
            assert next(response.iter_lines()).startswith("data: ")
        # leaving the block closes the connection while the upstream is still open
        deadline = time.monotonic() + 10
        while _rows(db)[0].finished_at is None:
            assert time.monotonic() < deadline, "request was not finalized"
            time.sleep(0.01)
        assert upstream.closed == 1
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.http_status, attempt.outcome) == (
        "cancelled",
        200,
        "cancelled",
    )
