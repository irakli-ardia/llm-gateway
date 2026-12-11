"""Test-only: serve the gateway on 127.0.0.1:8000 against a canned upstream, for browser checks.

Run from `backend/`: `uv run python -m tests.mock_serve`. Uses its own DB (`backend/data/mock.db`)
and a placeholder upstream key; reads `GATEWAY_ADMIN_TOKEN` and optional `GATEWAY_FAULT` from the
environment or `.env`. Create a gateway key on the Keys screen first.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import httpx
import uvicorn
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import ROOT, Settings, load_env, parse_fault
from app.db import make_engine
from app.main import create_app
from app.seed import migrate
from app.usage.models import ChatRequest, DeploymentAttempt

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


# (days ago, request id, outcome, attempts of (provider, outcome, input tokens, cost))
SEED: list[tuple[int, str, str, list[tuple[str, str, int | None, Decimal | None]]]] = [
    (0, "seed-a", "success", [("mock", "success", 12, Decimal("0.0000012"))]),
    (
        1,
        "seed-b",
        "success",
        [("mock", "error", None, None), ("mock", "success", 8, Decimal("0.0000008"))],
    ),
    (1, "seed-c", "error", [("mock", "error", None, None)]),
    (3, "seed-d", "success", [("mock", "success", 20, Decimal("0.000002"))]),
]


def seed_usage() -> None:
    """Add a small known dataset once, so the Usage screen has numbers at first run."""
    engine = make_engine(DB_PATH)
    with Session(engine) as session, session.begin():
        if session.scalar(select(ChatRequest.id).where(ChatRequest.id == "seed-a")):
            return
        noon = datetime.now(UTC).replace(hour=12, minute=0, second=0, microsecond=0)
        for ago, rid, outcome, attempts in SEED:
            at = noon - timedelta(days=ago)
            session.add(
                ChatRequest(
                    id=rid,
                    alias="smart-chat",
                    key_id=None,
                    started_at=at,
                    outcome=outcome,
                    latency_ms=100,
                    usage_complete=outcome == "success",
                )
            )
            session.flush()
            for no, (provider, result, tokens, cost) in enumerate(attempts, 1):
                session.add(DeploymentAttempt(
                    request_id=rid, attempt_no=no, provider=provider, deployment_id="mock",
                    upstream_model="mock", input_price_per_1m=Decimal(1),
                    output_price_per_1m=Decimal(1),
                    currency="USD", started_at=at, finished_at=at, latency_ms=50, outcome=result,
                    injected=False, input_tokens=tokens, output_tokens=None, cost=cost,
                    usage_complete=cost is not None,
                ))  # fmt: skip
    engine.dispose()


def main() -> None:
    env = load_env()
    if not env.get("GATEWAY_ADMIN_TOKEN"):
        raise SystemExit("GATEWAY_ADMIN_TOKEN is not set; run `make start` once or export it.")
    migrate(DB_PATH)
    seed_usage()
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
