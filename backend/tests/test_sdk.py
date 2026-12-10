"""Acceptance: the official OpenAI SDK against a loopback server; provider traffic is mocked."""

import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from openai import OpenAI

from app.config import Settings
from app.main import create_app

COMPLETION = {
    "id": "chatcmpl-1",
    "object": "chat.completion",
    "created": 1700000000,
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Hi!"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
}


@pytest.fixture
def base_url(db: Path) -> Iterator[str]:
    upstream = httpx.MockTransport(lambda _: httpx.Response(200, json=COMPLETION))
    app = create_app(Settings("upstream-test-key", "admin-test-token", db), upstream)
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.01)
    yield f"http://127.0.0.1:{sock.getsockname()[1]}/v1"
    server.should_exit = True
    thread.join(10)
    sock.close()


def test_openai_sdk_lists_models_and_completes(base_url: str, add_key: Callable[..., str]) -> None:
    client = OpenAI(base_url=base_url, api_key=add_key())

    assert [m.id for m in client.models.list()] == ["smart-chat"]

    raw = client.chat.completions.with_raw_response.create(
        model="smart-chat", messages=[{"role": "user", "content": "Hello"}], max_tokens=5
    )
    assert raw.headers["X-Gateway-Deployment"] == "smart-chat-primary"
    assert raw.headers["X-Request-ID"]
    completion = raw.parse()
    assert completion.model == "smart-chat"
    assert completion.choices[0].message.content == "Hi!"
    assert completion.usage is not None and completion.usage.total_tokens == 5
