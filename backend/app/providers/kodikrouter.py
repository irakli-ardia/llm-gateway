import json
from collections.abc import AsyncIterator

import httpx
from pydantic import ValidationError

from app.chat.schemas import ChatRequest, Chunk, Completion
from app.providers.base import UpstreamError

URL = "https://api.kodikrouter.ru/v1/chat/completions"
TIMEOUT_SECONDS = 60.0


def _check_status(response: httpx.Response) -> None:
    if response.status_code >= 400:
        raise UpstreamError("status", response.status_code)
    if not response.is_success:  # 1xx/3xx: nothing usable to pass on
        raise UpstreamError("bad_response")


def _parse_chunk(data: str) -> Chunk:
    """One SSE `data:` payload as a chunk; an error event raises with its numeric code."""
    try:
        payload = json.loads(data)
        if isinstance(payload, dict) and "error" in payload:
            error = payload["error"]
            code = error.get("code") if isinstance(error, dict) else None
            if type(code) is int and 400 <= code <= 599:
                raise UpstreamError("status", code)
            raise UpstreamError("bad_response")
        return Chunk.model_validate(payload)
    except (ValueError, ValidationError):  # invalid JSON or the wrong shape
        raise UpstreamError("bad_response") from None


class KodikRouter:
    def __init__(self, client: httpx.AsyncClient, api_key: str) -> None:
        self._client, self._api_key = client, api_key

    async def complete(self, upstream_model: str, request: ChatRequest) -> Completion:
        body = request.model_dump(exclude_none=True) | {"model": upstream_model}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            response = await self._client.post(
                URL, json=body, headers=headers, timeout=TIMEOUT_SECONDS
            )
        except httpx.TimeoutException:
            raise UpstreamError("timeout") from None
        except httpx.TransportError:
            raise UpstreamError("connection") from None
        except httpx.DecodingError:  # a corrupt Content-Encoding body; not a TransportError
            raise UpstreamError("bad_response") from None
        _check_status(response)
        try:
            return Completion.model_validate_json(response.content)
        except ValidationError:  # invalid JSON or the wrong shape
            raise UpstreamError("bad_response") from None

    async def stream(self, upstream_model: str, request: ChatRequest) -> AsyncIterator[Chunk]:
        """Upstream chunks until `[DONE]`; usage is always requested, the relay decides on it."""
        body = request.model_dump(exclude_none=True) | {
            "model": upstream_model,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            async with self._client.stream(
                "POST", URL, json=body, headers=headers, timeout=TIMEOUT_SECONDS
            ) as response:
                _check_status(response)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):  # blank, keepalive comment, event:, id:
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        return
                    yield _parse_chunk(data)
        except httpx.TimeoutException:
            raise UpstreamError("timeout") from None
        except httpx.TransportError:
            raise UpstreamError("connection") from None
        except httpx.DecodingError:  # a corrupt Content-Encoding body; not a TransportError
            raise UpstreamError("bad_response") from None
        raise UpstreamError("connection")  # EOF without [DONE]
