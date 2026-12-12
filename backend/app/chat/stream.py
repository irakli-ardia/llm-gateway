"""Relays a primed upstream stream and owns its lifecycle: finalized once, upstream closed."""

import json
import logging
from collections.abc import AsyncIterator
from typing import Any

import anyio
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

from app.chat.router import (
    Call,
    _classify,
    _finish,
    _ms,
    close_upstream,
    estimate_usage,
    prompt_estimate,
)
from app.chat.schemas import ChatRequest, Chunk, Usage
from app.keys.models import utcnow
from app.providers.base import UpstreamError
from app.usage.models import DeploymentAttempt

logger = logging.getLogger(__name__)


def _frame(body: Any) -> bytes:
    return f"data: {json.dumps(body)}\n\n".encode()


class Relay:
    def __init__(
        self,
        call: Call,
        request: ChatRequest,
        deployment_id: str,
        attempt: DeploymentAttempt,
        began: float,
        upstream: AsyncIterator[Chunk],
        first: Chunk,
    ) -> None:
        self.deployment_id = deployment_id
        self._call, self._alias, self._attempt, self._began = call, request.model, attempt, began
        self._include_usage = bool(request.stream_options and request.stream_options.include_usage)
        self._upstream, self._first = upstream, first
        self._usage: Usage | None = None
        self._prompt_tokens, self._chars = prompt_estimate(request), 0  # a count, never the text
        self._closed = False

    def _relay(self, chunk: Chunk) -> bytes | None:
        """The chunk rebuilt for the caller; usage is always collected, sent only on request."""
        if chunk.usage is not None:
            self._usage = chunk.usage
        self._chars += sum(len(c.delta.content or "") for c in chunk.choices)
        if not chunk.choices and not self._include_usage:
            return None
        body: dict[str, Any] = {
            "id": chunk.id,
            "object": "chat.completion.chunk",
            "created": chunk.created,
            "model": self._alias,
            "choices": [choice.model_dump() for choice in chunk.choices],
        }
        if self._include_usage:
            body["usage"] = chunk.usage.model_dump() if chunk.usage else None
        return _frame(body)

    async def body(self) -> AsyncIterator[bytes]:
        try:
            if frame := self._relay(self._first):
                yield frame
            async for chunk in self._upstream:
                if frame := self._relay(chunk):
                    yield frame
        except UpstreamError as error:  # committed: no fallback, the partial text stands
            gateway, _ = _classify(error)
            logger.warning(
                "Request %s: deployment %s failed mid-stream: %s",
                self._call.request_id,
                self.deployment_id,
                gateway.code,
            )
            await self.close("error", gateway.code, error.status)
            yield _frame(
                {
                    "error": {
                        "message": gateway.message,
                        "type": gateway.type,
                        "param": None,
                        "code": gateway.code,
                    }
                }
            )
            return
        except Exception as error:  # the type only: a message may carry request content
            logger.error("Request %s: unexpected %s", self._call.request_id, type(error).__name__)
            await self.close("error", "internal_error")
            yield _frame(
                {
                    "error": {
                        "message": "Internal gateway error.",
                        "type": "server_error",
                        "param": None,
                        "code": "internal_error",
                    }
                }
            )
            return
        await self.close("success")
        yield b"data: [DONE]\n\n"

    async def close(
        self, outcome: str, error_code: str | None = None, upstream_status: int | None = None
    ) -> None:
        """Idempotent: the first caller closes upstream and finalizes; later calls do nothing."""
        if self._closed:
            return
        self._closed = True
        with anyio.CancelScope(shield=True):  # runs to the end even while being cancelled
            await close_upstream(self._upstream, self._call.request_id)
            attempt = self._attempt
            attempt.outcome, attempt.error_code = outcome, error_code
            attempt.finished_at, attempt.latency_ms = utcnow(), _ms(self._began)
            if upstream_status is not None:
                attempt.upstream_status = upstream_status
            if self._usage is not None:
                attempt.input_tokens = self._usage.prompt_tokens
                attempt.output_tokens = self._usage.completion_tokens
            elif outcome == "success" or self._chars:  # a stream that failed with no text: none
                estimate_usage(attempt, self._prompt_tokens, self._chars)
            await _finish(
                self._call,
                outcome=outcome,
                http_status=200,  # committed: the caller already has (or was about to get) a 200
                deployment_id=self.deployment_id,
                error_code=error_code,
                final_attempt=attempt,
            )


class RelayResponse(StreamingResponse):
    """Closes the relay however the response ends, even before the body is first iterated."""

    def __init__(self, relay: Relay) -> None:
        headers = {"X-Gateway-Deployment": relay.deployment_id, "Cache-Control": "no-cache"}
        super().__init__(relay.body(), headers=headers, media_type="text/event-stream")
        self._relay = relay

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._relay.close("cancelled")
