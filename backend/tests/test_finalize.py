# ruff: noqa: F401, F811  (make_api and upstream are fixtures imported from test_routing)
import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from conftest import TEST_CATALOG
from fastapi.testclient import TestClient
from test_limits import CAPPED, PATH, TIMEOUT, admin_key, amounts, held, total, with_app
from test_routing import BODY, Upstream, _rows, make_api, upstream
from test_streaming import _chunk

from app.chat.catalog import load_catalog
from app.chat.router import Call, complete, stream
from app.chat.schemas import ChatRequest as ChatRequestBody
from app.config import Settings
from app.db import make_engine
from app.main import create_app
from app.providers.kodikrouter import KodikRouter
from app.usage.ledger import start_request

STREAM = BODY | {"stream": True}
SECRET = "secret-prompt-text"


def _boom(_: httpx.Request) -> httpx.Response:
    raise ValueError(SECRET)


class _Body(httpx.AsyncByteStream):
    """An SSE body that yields `pieces`, then raises (or hangs), counting closes."""

    def __init__(
        self,
        pieces: list[bytes],
        closed: list[int],
        *,
        hang: bool = False,
        started: asyncio.Event | None = None,
    ) -> None:
        self.pieces, self.closed, self.hang, self.started = pieces, closed, hang, started

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self.pieces:
            yield piece
        if self.hang:
            if self.started is not None:
                self.started.set()
            await asyncio.Event().wait()
        raise ValueError(SECRET)

    async def aclose(self) -> None:
        self.closed.append(1)


def _assert_error_row(db: Path, caplog: pytest.LogCaptureFixture, http_status: int) -> None:
    request, (attempt,) = _rows(db)
    assert (request.outcome, request.http_status, request.error_code) == (
        "error",
        http_status,
        "internal_error",
    )
    assert request.finished_at is not None
    assert (attempt.outcome, attempt.error_code) == ("error", "internal_error")
    assert (attempt.input_tokens, attempt.output_tokens, attempt.cost) == (None, None, None)
    assert "ValueError" in caplog.text
    assert SECRET not in caplog.text


def test_unexpected_exception_finalizes_the_row_as_error(
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    db: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    upstream.reply = _boom
    with caplog.at_level(logging.INFO):
        response = make_api().post(PATH, json=BODY)

    assert response.status_code == 500
    assert response.json()["error"]["type"] == "server_error"
    _assert_error_row(db, caplog, 500)


def test_unexpected_exception_before_the_first_chunk_finalizes_and_closes(
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    db: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    closed: list[int] = []
    upstream.reply = lambda _: httpx.Response(200, stream=_Body([], closed))
    with caplog.at_level(logging.INFO):
        response = make_api().post(PATH, json=STREAM)

    assert response.status_code == 500
    _assert_error_row(db, caplog, 500)
    assert closed == [1]


def test_unexpected_exception_after_the_first_chunk_finalizes_as_error(
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    db: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    closed: list[int] = []
    upstream.reply = lambda _: httpx.Response(200, stream=_Body([_chunk("Hel")], closed))
    with caplog.at_level(logging.INFO):
        response = make_api().post(PATH, json=STREAM)

    assert response.status_code == 200
    assert "[DONE]" not in response.text
    assert SECRET not in response.text
    assert json.loads(response.text.split("data: ")[-1])["error"]["code"] == "internal_error"
    _assert_error_row(db, caplog, 200)
    assert closed == [1]


@pytest.mark.parametrize("streaming", [False, True])
def test_cancelling_mid_upstream_finalizes_cancelled_and_closes(streaming: bool, db: Path) -> None:
    closed: list[int] = []

    async def run() -> None:
        started = asyncio.Event()  # set by the mocked upstream once the call is in flight

        async def hang(_: httpx.Request) -> httpx.Response:
            started.set()
            await asyncio.Event().wait()
            raise AssertionError("unreachable")

        transport = httpx.MockTransport(
            (lambda _: httpx.Response(200, stream=_Body([], closed, hang=True, started=started)))
            if streaming
            else hang
        )
        engine = make_engine(db)
        try:
            start_request(engine, "r1", None, "smart-chat", streaming)
            call = Call(engine, "r1", time.monotonic(), None)
            request = ChatRequestBody.model_validate(STREAM if streaming else BODY)
            async with httpx.AsyncClient(transport=transport) as client:
                providers = {"kodikrouter": KodikRouter(client, "upstream-test-key")}
                send = stream if streaming else complete
                task = asyncio.create_task(
                    send(request, load_catalog(TEST_CATALOG), providers, call)
                )
                try:
                    await asyncio.wait_for(started.wait(), TIMEOUT)
                finally:  # a failed wait must not leave the call hanging
                    task.cancel()
                results = await asyncio.gather(task, return_exceptions=True)
                assert isinstance(results[0], asyncio.CancelledError)
        finally:
            engine.dispose()

    asyncio.run(asyncio.wait_for(run(), TIMEOUT * 2))
    request_row, (attempt,) = _rows(db)
    assert (request_row.outcome, request_row.finished_at is not None) == ("cancelled", True)
    assert (attempt.outcome, attempt.input_tokens, attempt.cost) == ("cancelled", None, None)
    assert closed == ([1] if streaming else [])


@pytest.mark.parametrize("ending", ["exception", "stream_exception", "cancelled"])
def test_unknown_usage_keeps_the_budget_hold_charged(db: Path, ending: str) -> None:
    """Through the route: an unmapped failure or a cancel may have been billed, so it stays held."""
    started = asyncio.Event()

    async def upstream(_: httpx.Request) -> httpx.Response:
        if ending == "exception":
            raise ValueError(SECRET)
        if ending == "stream_exception":
            return httpx.Response(200, stream=_Body([], []))
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    settings = Settings("upstream-test-key", "admin-test-token", db)
    app = create_app(settings, httpx.MockTransport(upstream))
    body = CAPPED | {"stream": ending == "stream_exception"}

    async def scenario(client: httpx.AsyncClient) -> None:
        key = await admin_key(client, budget=str(total(app) * Decimal("1.5")))
        if ending == "cancelled":
            task = asyncio.create_task(client.post(PATH, json=body, headers=key))
            try:
                await asyncio.wait_for(started.wait(), TIMEOUT)
            finally:
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        else:
            assert (await client.post(PATH, json=body, headers=key)).status_code == 500

    with_app(app, scenario)
    request, (attempt,) = _rows(db)
    assert request.outcome == ("cancelled" if ending == "cancelled" else "error")
    assert attempt.cost is None
    assert held(db) == [
        amounts(app)[0]
    ]  # the tried deployment stays charged; the untried one is freed
