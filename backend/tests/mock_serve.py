"""Test-only: serve the gateway on 127.0.0.1:8000 against a canned upstream, for browser checks.

Run from `backend/`: `uv run python -m tests.mock_serve`. Uses its own DB (`backend/data/mock.db`)
and a placeholder upstream key; reads `GATEWAY_ADMIN_TOKEN` and optional `GATEWAY_FAULT` from the
environment or `.env`. Create a gateway key on the Keys screen first.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import uvicorn

from app.config import ROOT, Settings, load_env, parse_fault
from app.main import create_app
from app.seed import migrate

DB_PATH = ROOT / "backend" / "data" / "mock.db"
WORDS = "This is a canned answer from the mock upstream, streamed one word at a time.".split(" ")
USAGE = {"prompt_tokens": 12, "completion_tokens": len(WORDS), "total_tokens": 12 + len(WORDS)}
DELAY_S = 0.3  # slow enough to watch deltas arrive and press Stop


def _frame(choices: list[dict[str, Any]], **extra: Any) -> bytes:
    body = {"id": "mock-1", "object": "chat.completion.chunk", "created": 1, "choices": choices}
    return f"data: {json.dumps(body | extra)}\n\n".encode()


class SlowStream(httpx.AsyncByteStream):
    async def __aiter__(self) -> AsyncIterator[bytes]:
        for i, word in enumerate(WORDS):
            delta = {"content": word if i == 0 else f" {word}"}
            yield _frame([{"index": 0, "delta": delta, "finish_reason": None}])
            await asyncio.sleep(DELAY_S)
        yield _frame([], usage=USAGE)
        yield b"data: [DONE]\n\n"


def reply(request: httpx.Request) -> httpx.Response:
    if json.loads(request.content).get("stream"):
        headers = {"Content-Type": "text/event-stream"}
        return httpx.Response(200, headers=headers, stream=SlowStream())
    message = {"role": "assistant", "content": " ".join(WORDS)}
    choice = {"index": 0, "message": message, "finish_reason": "stop"}
    body = {"id": "mock-1", "object": "chat.completion", "created": 1, "choices": [choice]}
    return httpx.Response(200, json=body | {"usage": USAGE})


def main() -> None:
    env = load_env()
    if not env.get("GATEWAY_ADMIN_TOKEN"):
        raise SystemExit("GATEWAY_ADMIN_TOKEN is not set; run `make start` once or export it.")
    migrate(DB_PATH)
    settings = Settings(
        "mock-placeholder-key",
        env["GATEWAY_ADMIN_TOKEN"],
        DB_PATH,
        parse_fault(env.get("GATEWAY_FAULT", "")),
    )
    app = create_app(settings, httpx.MockTransport(reply))
    uvicorn.run(app, host="127.0.0.1", port=8000)


if __name__ == "__main__":
    main()
