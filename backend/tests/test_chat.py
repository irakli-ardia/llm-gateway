import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.providers.kodikrouter import URL

COMPLETION: dict[str, object] = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 1700000000,
    "model": "openai/gpt-4o-mini",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Hi!", "refusal": None},
            "finish_reason": "stop",
            "logprobs": None,
        }
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    "system_fingerprint": "fp_upstream",
}
MESSAGES = [{"role": "user", "content": "Hello"}]
BODY = {"model": "smart-chat", "messages": MESSAGES}
PATH = "/v1/chat/completions"


class Upstream:
    """Mock provider transport: records each request and answers with `reply`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.reply: Callable[[httpx.Request], httpx.Response] = lambda _: httpx.Response(
            200, json=COMPLETION
        )

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.reply(request)


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def chat_app(db: Path, upstream: Upstream) -> FastAPI:
    settings = Settings("upstream-test-key", "admin-test-token", db)
    return create_app(settings, httpx.MockTransport(upstream))


@pytest.fixture
def api(chat_app: FastAPI, add_key: Callable[..., str]) -> Iterator[TestClient]:
    with TestClient(chat_app, headers={"Authorization": f"Bearer {add_key()}"}) as c:
        yield c


def test_success_sends_upstream_id_and_returns_alias(api: TestClient, upstream: Upstream) -> None:
    response = api.post(PATH, json=BODY | {"max_tokens": 5, "temperature": 0.5})

    assert response.status_code == 200
    (sent,) = upstream.requests
    assert str(sent.url) == URL
    assert sent.headers["Authorization"] == "Bearer upstream-test-key"
    assert sent.extensions["timeout"]["read"] == 60.0
    assert json.loads(sent.content) == {
        "model": "openai/gpt-4o-mini",
        "messages": MESSAGES,
        "temperature": 0.5,
        "max_tokens": 5,
        "stream": False,
    }
    assert response.headers["X-Gateway-Deployment"] == "smart-chat-primary"
    assert len(response.headers["X-Request-ID"]) == 32
    assert response.json() == {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1700000000,
        "model": "smart-chat",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "Hi!"},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


def test_missing_usage_is_null(api: TestClient, upstream: Upstream) -> None:
    body = {k: v for k, v in COMPLETION.items() if k != "usage"}
    upstream.reply = lambda _: httpx.Response(200, json=body)
    assert api.post(PATH, json=BODY).json()["usage"] is None


@pytest.mark.parametrize(
    "change",
    [
        {"stream_options": {"include_usage": True}},  # without stream: true
        {"extra": 1},
        {"temperature": 2.5},
        {"max_tokens": 0},
        {"messages": []},
        {"messages": [{"role": "tool", "content": "x"}]},
        {"messages": [{"role": "user", "content": ["x"]}]},
        {"messages": MESSAGES * 257},
        {"messages": [{"role": "user", "content": "x" * 200_001}]},
    ],
)
def test_invalid_request_is_400(
    change: dict[str, Any], api: TestClient, upstream: Upstream
) -> None:
    response = api.post(PATH, json=BODY | change)
    assert response.status_code == 400
    error = response.json()["error"]
    assert (error["type"], error["code"], error["param"]) == (
        "invalid_request_error",
        "invalid_request_error",
        None,
    )
    assert response.headers["X-Request-ID"]
    assert upstream.requests == []


@pytest.mark.parametrize(
    "messages",
    [MESSAGES * 256, [{"role": "user", "content": "x" * 200_000}]],
    ids=["256-messages", "200000-characters"],
)
def test_size_limit_boundaries_are_accepted(
    messages: list[dict[str, str]], api: TestClient, upstream: Upstream
) -> None:
    assert api.post(PATH, json=BODY | {"messages": messages}).status_code == 200
    assert len(upstream.requests) == 1


def test_unknown_model_is_404(api: TestClient, upstream: Upstream) -> None:
    response = api.post(PATH, json=BODY | {"model": "no-such-alias"})
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_found"
    assert "no-such-alias" not in response.text
    assert upstream.requests == []


def test_missing_key_is_401_without_upstream_call(chat_app: FastAPI, upstream: Upstream) -> None:
    with TestClient(chat_app) as c:
        response = c.post(PATH, json=BODY)
    assert response.status_code == 401
    assert upstream.requests == []


def _raise(error: type[httpx.TransportError]) -> Callable[[httpx.Request], httpx.Response]:
    def reply(request: httpx.Request) -> httpx.Response:
        raise error("upstream detail", request=request)

    return reply


@pytest.mark.parametrize(
    ("reply", "status", "code"),
    [
        (_raise(httpx.ReadTimeout), 504, "upstream_timeout"),
        (_raise(httpx.ConnectError), 502, "upstream_unavailable"),
        (lambda _: httpx.Response(200, text="not json"), 502, "upstream_bad_response"),
        (
            lambda _: httpx.Response(200, json={**COMPLETION, "choices": []}),
            502,
            "upstream_bad_response",
        ),
        (
            lambda _: httpx.Response(200, json={**COMPLETION, "object": "list"}),
            502,
            "upstream_bad_response",
        ),
        (lambda _: httpx.Response(402, json={"error": "upstream detail"}), 402, "upstream_error"),
    ],
)
def test_upstream_failure_is_sanitized(
    reply: Callable[[httpx.Request], httpx.Response],
    status: int,
    code: str,
    api: TestClient,
    upstream: Upstream,
) -> None:
    upstream.reply = reply
    response = api.post(PATH, json=BODY)
    assert response.status_code == status
    assert response.json()["error"]["code"] == code
    assert "upstream detail" not in response.text
    assert "X-Gateway-Deployment" not in response.headers
    assert response.headers["X-Request-ID"]
