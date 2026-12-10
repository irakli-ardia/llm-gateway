from collections.abc import AsyncIterator
from typing import Literal, Protocol

from app.chat.schemas import ChatRequest, Chunk, Completion

UpstreamErrorKind = Literal["timeout", "connection", "bad_response", "status"]


class UpstreamError(Exception):
    """A sanitized upstream failure: kind and status only, never the upstream body."""

    def __init__(self, kind: UpstreamErrorKind, status: int | None = None) -> None:
        super().__init__(kind if status is None else f"{kind} {status}")
        self.kind, self.status = kind, status


class Provider(Protocol):
    async def complete(self, upstream_model: str, request: ChatRequest) -> Completion: ...

    def stream(self, upstream_model: str, request: ChatRequest) -> AsyncIterator[Chunk]: ...
