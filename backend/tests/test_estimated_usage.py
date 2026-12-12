# ruff: noqa: F401, F811  (make_api and upstream are fixtures imported from test_routing)
import asyncio
import logging
import time
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from conftest import TEST_CATALOG
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from test_finalize import _Body
from test_routing import (
    BODY,
    FALLBACK,
    Upstream,
    _models,
    _primary_fails,
    _raise,
    _rows,
    _status,
    make_api,
    upstream,
)
from test_streaming import DONE, USAGE_CHUNK, _chunk

from app.chat.catalog import load_catalog
from app.chat.router import Call, stream
from app.chat.schemas import ChatRequest as ChatRequestBody
from app.config import Fault
from app.db import make_engine
from app.providers.kodikrouter import KodikRouter
from app.usage.ledger import start_request
from app.usage.models import DeploymentAttempt

PATH = "/v1/chat/completions"
STREAM = BODY | {"stream": True}
NO_USAGE = {
    "id": "c1",
    "object": "chat.completion",
    "created": 1,
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "x" * 8}, "finish_reason": "stop"}
    ],
}
PROMPT_TOKENS = 6  # "Hello": ceil(5 / 4) + 4 per-message overhead
SECRET = "secret-prompt-text"


def _assert_unreported(attempt: object) -> None:
    for name in ("input_tokens", "output_tokens", "cost"):
        assert getattr(attempt, name) is None
    assert attempt.usage_complete is False  # type: ignore[attr-defined]


def test_success_without_usage_stores_an_estimate(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    upstream.reply = lambda _: httpx.Response(200, json=NO_USAGE)
    assert make_api().post(PATH, json=BODY).status_code == 200

    request, (attempt,) = _rows(db)
    _assert_unreported(attempt)
    assert request.usage_complete is False
    assert (attempt.estimated_input_tokens, attempt.estimated_output_tokens) == (PROMPT_TOKENS, 2)
    assert attempt.estimated_cost is not None and attempt.estimated_cost > Decimal(0)


def test_reported_usage_gets_no_estimate(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    assert make_api().post(PATH, json=BODY).status_code == 200

    _, (attempt,) = _rows(db)
    assert attempt.usage_complete is True
    assert (attempt.estimated_input_tokens, attempt.estimated_output_tokens) == (None, None)
    assert attempt.estimated_cost is None


def test_stream_without_a_usage_chunk_stores_an_estimate(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    pieces = [_chunk("Hel"), _chunk("lo wo"), DONE]  # 8 characters of visible text
    upstream.reply = lambda _: httpx.Response(200, content=b"".join(pieces))
    assert make_api().post(PATH, json=STREAM).status_code == 200

    request, (attempt,) = _rows(db)
    assert request.outcome == "success"
    _assert_unreported(attempt)
    assert (attempt.estimated_input_tokens, attempt.estimated_output_tokens) == (PROMPT_TOKENS, 2)
    assert attempt.estimated_cost is not None


def test_stream_with_a_usage_chunk_gets_no_estimate(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    pieces = [_chunk("Hello"), USAGE_CHUNK, DONE]
    upstream.reply = lambda _: httpx.Response(200, content=b"".join(pieces))
    assert make_api().post(PATH, json=STREAM).status_code == 200

    _, (attempt,) = _rows(db)
    assert attempt.usage_complete is True
    assert attempt.estimated_input_tokens is None and attempt.estimated_cost is None


def test_cancelled_stream_after_visible_text_stores_an_estimate(db: Path) -> None:
    closed: list[int] = []

    async def run() -> None:
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, stream=_Body([_chunk("Hello wor")], closed, hang=True))
        )
        engine = make_engine(db)
        try:
            start_request(engine, "r1", None, "smart-chat", True)
            call = Call(engine, "r1", time.monotonic(), None)
            request = ChatRequestBody.model_validate(STREAM)
            async with httpx.AsyncClient(transport=transport) as client:
                providers = {"kodikrouter": KodikRouter(client, "upstream-test-key")}
                relay = await stream(request, load_catalog(TEST_CATALOG), providers, call)
                await anext(relay.body())  # the caller saw the text, then disconnects
                await relay.close("cancelled")
        finally:
            engine.dispose()

    asyncio.run(asyncio.wait_for(run(), 10))
    request_row, (attempt,) = _rows(db)
    assert request_row.outcome == "cancelled"
    _assert_unreported(attempt)
    assert (attempt.estimated_input_tokens, attempt.estimated_output_tokens) == (PROMPT_TOKENS, 3)
    assert attempt.estimated_cost is not None


@pytest.mark.parametrize("stream_it", [False, True])
def test_failures_before_output_record_no_estimate(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path, stream_it: bool
) -> None:
    upstream.reply = _status(400)
    assert make_api().post(PATH, json=STREAM if stream_it else BODY).status_code == 400

    _, (attempt,) = _rows(db)
    assert (attempt.estimated_input_tokens, attempt.estimated_cost) == (None, None)


def test_skipped_and_injected_attempts_record_no_estimate(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    fault = Fault("smart-chat-primary", None)
    assert make_api(fault=fault).post(PATH, json=BODY).status_code == 200  # fallback answers

    _, attempts = _rows(db)
    first = attempts[0]
    assert first.injected is True
    assert (first.estimated_input_tokens, first.estimated_cost) == (None, None)


def test_circuit_skipped_attempt_records_no_estimate_and_no_upstream_call(
    make_api: Callable[..., TestClient], upstream: Upstream, db: Path
) -> None:
    upstream.reply = _primary_fails(_raise(httpx.ConnectError))
    api = make_api()
    assert [api.post(PATH, json=BODY).status_code for _ in range(3)] == [502, 502, 502]
    upstream.requests.clear()

    assert api.post(PATH, json=BODY).status_code == 200  # the open primary is skipped

    assert _models(upstream) == [FALLBACK]  # nothing was sent to the skipped one
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            (skipped,) = session.scalars(
                select(DeploymentAttempt).where(DeploymentAttempt.outcome == "skipped")
            ).all()
    finally:
        engine.dispose()
    assert (skipped.error_code, skipped.deployment_id) == ("circuit_open", "smart-chat-primary")
    assert (skipped.estimated_input_tokens, skipped.estimated_output_tokens) == (None, None)
    assert skipped.estimated_cost is None


def test_estimating_does_not_log_prompt_or_output(
    make_api: Callable[..., TestClient],
    upstream: Upstream,
    caplog: pytest.LogCaptureFixture,
) -> None:
    upstream.reply = lambda _: httpx.Response(200, json=NO_USAGE)
    body = BODY | {"messages": [{"role": "user", "content": SECRET}]}
    with caplog.at_level(logging.DEBUG):
        assert make_api().post(PATH, json=body).status_code == 200
    assert SECRET not in caplog.text and "x" * 8 not in caplog.text
