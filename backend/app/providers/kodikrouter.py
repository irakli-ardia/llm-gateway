import httpx
from pydantic import ValidationError

from app.chat.schemas import ChatRequest, Completion
from app.providers.base import UpstreamError

URL = "https://api.kodikrouter.ru/v1/chat/completions"
TIMEOUT_SECONDS = 60.0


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
        if response.status_code >= 400:
            raise UpstreamError("status", response.status_code)
        if not response.is_success:  # 1xx/3xx: nothing usable to pass on
            raise UpstreamError("bad_response")
        try:
            return Completion.model_validate_json(response.content)
        except ValidationError:  # invalid JSON or the wrong shape
            raise UpstreamError("bad_response") from None
