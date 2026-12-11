"""A generic OpenAI-compatible provider: own key and base URL, KodikRouter's wire handling."""

from collections.abc import AsyncIterator

import httpx
from pydantic import ValidationError

from app.chat.schemas import ChatRequest, Chunk, Completion
from app.providers.base import UpstreamError
from app.providers.kodikrouter import TIMEOUT_SECONDS, _check_status, _parse_chunk


class OpenAICompat:
    def __init__(self, client: httpx.AsyncClient, api_key: str, base_url: str) -> None:
        self._client, self._api_key = client, api_key
        self._url = base_url.rstrip("/") + "/chat/completions"

    async def complete(self, upstream_model: str, request: ChatRequest) -> Completion:
        body = request.model_dump(exclude_none=True) | {"model": upstream_model}
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            response = await self._client.post(
                self._url, json=body, headers=headers, timeout=TIMEOUT_SECONDS
            )
        except httpx.TimeoutException:
            raise UpstreamError("timeout") from None
        except httpx.TransportError:
            raise UpstreamError("connection") from None
        except httpx.DecodingError:
            raise UpstreamError("bad_response") from None
        _check_status(response)
        try:
            return Completion.model_validate_json(response.content)
        except ValidationError:
            raise UpstreamError("bad_response") from None

    async def stream(self, upstream_model: str, request: ChatRequest) -> AsyncIterator[Chunk]:
        body = request.model_dump(exclude_none=True) | {
            "model": upstream_model,
            "stream": True,
            "stream_options": {"include_usage": True},
        }
        headers = {"Authorization": f"Bearer {self._api_key}"}
        try:
            async with self._client.stream(
                "POST", self._url, json=body, headers=headers, timeout=TIMEOUT_SECONDS
            ) as response:
                _check_status(response)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line.removeprefix("data:").strip()
                    if data == "[DONE]":
                        return
                    yield _parse_chunk(data)
        except httpx.TimeoutException:
            raise UpstreamError("timeout") from None
        except httpx.TransportError:
            raise UpstreamError("connection") from None
        except httpx.DecodingError:
            raise UpstreamError("bad_response") from None
        raise UpstreamError("connection")  # EOF without [DONE]
