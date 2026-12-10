import asyncio
import json
from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from pydantic import ValidationError

from app.chat.schemas import ChatRequest, Chunk
from app.providers.base import UpstreamError
from app.providers.kodikrouter import URL, KodikRouter

REQUEST = ChatRequest.model_validate(
    {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}], "stream": True}
)
Reply = Callable[[httpx.Request], httpx.Response]


def _chunk(content: str) -> str:
    choice = {"index": 0, "delta": {"content": content}, "finish_reason": None}
    body = {"id": "c1", "object": "chat.completion.chunk", "created": 1, "choices": [choice]}
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"


USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
USAGE_CHUNK = "data: " + json.dumps(
    {"id": "c1", "object": "chat.completion.chunk", "created": 1, "choices": [], "usage": USAGE}
)


def _sse(*pieces: bytes) -> Reply:
    async def body() -> AsyncIterator[bytes]:
        for piece in pieces:
            yield piece

    return lambda _: httpx.Response(200, content=body())


def _run(reply: Reply) -> tuple[list[Chunk], list[httpx.Request]]:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return reply(request)

    async def collect() -> list[Chunk]:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return [c async for c in KodikRouter(client, "upstream-key").stream("up/m", REQUEST)]

    return asyncio.run(collect()), sent


def test_stream_parses_split_frames_and_skips_non_data_lines() -> None:
    text = (
        ": keepalive\n\nevent: message\n"
        + _chunk("Héllo")
        + _chunk(" world")
        + USAGE_CHUNK
        + "\n\ndata: [DONE]\n\n"
        + _chunk("after done")
    ).encode()
    split = text.index("é".encode()) + 1  # cut a frame inside a multibyte character
    chunks, (sent,) = _run(_sse(text[:split], text[split:]))

    assert [c.choices[0].delta.content for c in chunks[:2]] == ["Héllo", " world"]
    assert chunks[2].choices == [] and chunks[2].usage is not None
    assert len(chunks) == 3
    assert str(sent.url) == URL
    assert sent.headers["Authorization"] == "Bearer upstream-key"
    assert json.loads(sent.content) == {
        "model": "up/m",
        "messages": [{"role": "user", "content": "Hi"}],
        "stream": True,
        "stream_options": {"include_usage": True},
    }


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("detail", request=request)


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("detail", request=request)


@pytest.mark.parametrize(
    ("reply", "kind", "status"),
    [
        (lambda _: httpx.Response(503, text="detail"), "status", 503),
        (_timeout, "timeout", None),
        (_refused, "connection", None),
        (_sse(_chunk("partial").encode()), "connection", None),  # EOF without [DONE]
        (_sse(b'data: {"error": {"code": 429, "message": "x"}}\n\n'), "status", 429),
        (_sse(b'data: {"error": {"code": "rate_limited"}}\n\n'), "bad_response", None),
        (_sse(b'data: {"error": {"code": 200}}\n\n'), "bad_response", None),
        (_sse(b"data: not json\n\n"), "bad_response", None),
        (_sse(b'data: {"object": "chat.completion.chunk"}\n\n'), "bad_response", None),
    ],
)
def test_stream_failures_raise_sanitized_errors(
    reply: Reply, kind: str, status: int | None
) -> None:
    with pytest.raises(UpstreamError) as caught:
        _run(reply)
    assert (caught.value.kind, caught.value.status) == (kind, status)
    assert "detail" not in str(caught.value)


def test_stream_options_require_stream() -> None:
    body = REQUEST.model_dump() | {"stream": False, "stream_options": {"include_usage": True}}
    with pytest.raises(ValidationError):
        ChatRequest.model_validate(body)
