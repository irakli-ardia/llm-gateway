import asyncio
import json
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.chat.catalog import Catalog
from app.chat.schemas import ChatRequest
from app.config import Settings
from app.db import make_engine
from app.main import create_app
from app.providers.base import UpstreamError
from app.providers.openai_compat import OpenAICompat
from app.usage.models import ChatRequest as RequestRow
from app.usage.models import DeploymentAttempt

REQUEST = ChatRequest.model_validate(
    {"model": "smart-chat", "messages": [{"role": "user", "content": "Hi"}]}
)
COMPLETION = {
    "id": "c1",
    "object": "chat.completion",
    "created": 1,
    "model": "up/m",
    "choices": [
        {"index": 0, "message": {"role": "assistant", "content": "Hi!"}, "finish_reason": "stop"}
    ],
    "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
}
CHUNK = {
    "id": "c1",
    "object": "chat.completion.chunk",
    "created": 1,
    "choices": [{"index": 0, "delta": {"content": "Hi"}, "finish_reason": None}],
}


def _provider(handler: object, base_url: str = "https://compat.test/v1/") -> OpenAICompat:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))  # type: ignore[arg-type]
    return OpenAICompat(client, "compat-key", base_url)


def test_complete_posts_to_the_base_url_with_its_own_key() -> None:
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json=COMPLETION)

    completion = asyncio.run(_provider(handler).complete("up/m", REQUEST))

    assert completion.choices[0].message.content == "Hi!"
    assert str(sent[0].url) == "https://compat.test/v1/chat/completions"
    assert sent[0].headers["Authorization"] == "Bearer compat-key"
    assert json.loads(sent[0].content)["model"] == "up/m"


def test_stream_yields_chunks_until_done() -> None:
    text = f"data: {json.dumps(CHUNK)}\n\ndata: [DONE]\n\n"

    chunks = asyncio.run(_collect(_provider(lambda _: httpx.Response(200, text=text))))

    assert [c.choices[0].delta.content for c in chunks] == ["Hi"]


async def _collect(provider: OpenAICompat) -> list:  # type: ignore[type-arg]
    return [c async for c in provider.stream("up/m", REQUEST)]


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("detail", request=request)


def _refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("detail", request=request)


@pytest.mark.parametrize(
    ("reply", "kind", "status"),
    [
        (lambda _: httpx.Response(503, text="detail"), "status", 503),
        (lambda _: httpx.Response(200, text="not json"), "bad_response", None),
        (_timeout, "timeout", None),
        (_refused, "connection", None),
    ],
)
def test_complete_failures_raise_sanitized_errors(
    reply: object, kind: str, status: int | None
) -> None:
    with pytest.raises(UpstreamError) as caught:
        asyncio.run(_provider(reply).complete("up/m", REQUEST))
    assert (caught.value.kind, caught.value.status) == (kind, status)


@pytest.mark.parametrize(
    ("reply", "kind", "status"),
    [
        (lambda _: httpx.Response(429, text="detail"), "status", 429),
        (lambda _: httpx.Response(200, text="data: not json\n\n"), "bad_response", None),
        (lambda _: httpx.Response(200, text=f"data: {json.dumps(CHUNK)}\n\n"), "connection", None),
        (_timeout, "timeout", None),
    ],
)
def test_stream_failures_raise_sanitized_errors(
    reply: object, kind: str, status: int | None
) -> None:
    with pytest.raises(UpstreamError) as caught:
        asyncio.run(_collect(_provider(reply)))
    assert (caught.value.kind, caught.value.status) == (kind, status)


def _catalog(provider: str) -> Catalog:
    deployment = {
        "id": "d1",
        "provider": provider,
        "upstream_model": "m",
        "input_price_per_1m": "0",
        "output_price_per_1m": "0",
    }
    return Catalog.model_validate(
        {
            "verified": False,
            "currency": "USD",
            "models": [{"alias": "a", "deployments": [deployment]}],
        }
    )


def _start(db: Path, provider: str, monkeypatch: pytest.MonkeyPatch, **compat: str) -> None:
    monkeypatch.setattr("app.main.load_catalog", lambda: _catalog(provider))
    settings = Settings(
        "k",
        "t",
        db,
        None,
        compat.get("openai_compat_api_key", ""),
        compat.get("openai_compat_base_url", ""),
    )
    with TestClient(create_app(settings)):
        pass


def test_missing_compat_settings_fail_startup_only_when_the_catalog_uses_it(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _start(db, "kodikrouter", monkeypatch)  # unused: no settings needed
    with pytest.raises(RuntimeError, match="OPENAI_COMPAT_API_KEY"):
        _start(db, "openai-compat", monkeypatch)
    with pytest.raises(RuntimeError, match="OPENAI_COMPAT_BASE_URL"):
        _start(db, "openai-compat", monkeypatch, openai_compat_api_key="x")
    _start(
        db,
        "openai-compat",
        monkeypatch,
        openai_compat_api_key="x",
        openai_compat_base_url="https://compat.test/v1",
    )


BASE_URL = "https://compat.test/v1"


def _gateway(
    db: Path,
    key: str,
    monkeypatch: pytest.MonkeyPatch,
    upstream: list[httpx.Request],
    reply: Callable[[httpx.Request], httpx.Response],
) -> TestClient:
    def handler(request: httpx.Request) -> httpx.Response:
        upstream.append(request)
        return reply(request)

    monkeypatch.setattr("app.main.load_catalog", lambda: _catalog("openai-compat"))
    settings = Settings("kodik-dummy", "t", db, None, "compat-dummy", BASE_URL)
    app = create_app(settings, httpx.MockTransport(handler))
    return TestClient(app, headers={"Authorization": f"Bearer {key}"})


def _attempt_provider(db: Path) -> tuple[str, str]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            (attempt,) = session.scalars(select(DeploymentAttempt)).all()
            return attempt.provider, attempt.deployment_id
    finally:
        engine.dispose()


def test_gateway_routes_a_completion_through_the_compat_provider(
    db: Path, add_key: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[httpx.Request] = []
    body = {"model": "a", "messages": [{"role": "user", "content": "Hi"}]}
    with _gateway(
        db, add_key(), monkeypatch, sent, lambda _: httpx.Response(200, json=COMPLETION)
    ) as client:
        response = client.post("/v1/chat/completions", json=body)

    assert response.status_code == 200
    assert response.json()["choices"][0]["message"]["content"] == "Hi!"
    assert response.json()["model"] == "a"
    (request,) = sent
    assert str(request.url) == f"{BASE_URL}/chat/completions"
    assert request.headers["Authorization"] == "Bearer compat-dummy"
    assert json.loads(request.content)["model"] == "m"
    assert _attempt_provider(db) == ("openai-compat", "d1")


def test_gateway_streams_through_the_compat_provider(
    db: Path, add_key: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    sent: list[httpx.Request] = []
    text = f"data: {json.dumps(CHUNK)}\n\ndata: [DONE]\n\n"
    body = {"model": "a", "stream": True, "messages": [{"role": "user", "content": "Hi"}]}
    with _gateway(
        db, add_key(), monkeypatch, sent, lambda _: httpx.Response(200, text=text)
    ) as client:
        response = client.post("/v1/chat/completions", json=body)

    assert response.status_code == 200
    assert '"content":"Hi"' in response.text.replace(" ", "")
    assert response.text.rstrip().endswith("data: [DONE]")
    (request,) = sent
    assert str(request.url) == f"{BASE_URL}/chat/completions"
    assert request.headers["Authorization"] == "Bearer compat-dummy"
    assert _attempt_provider(db) == ("openai-compat", "d1")


def test_gateway_falls_back_from_kodikrouter_to_the_compat_provider(
    db: Path, add_key: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    deployments = [
        {
            "id": id_,
            "provider": provider,
            "upstream_model": model,
            "input_price_per_1m": "0",
            "output_price_per_1m": "0",
        }
        for id_, provider, model in [("d1", "kodikrouter", "p/m"), ("d2", "openai-compat", "c/m")]
    ]
    catalog = Catalog.model_validate(
        {
            "verified": False,
            "currency": "USD",
            "models": [{"alias": "a", "deployments": deployments}],
        }
    )
    monkeypatch.setattr("app.main.load_catalog", lambda: catalog)
    sent: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        if request.url.host == "compat.test":
            return httpx.Response(200, json=COMPLETION)
        return httpx.Response(503, json={"error": "upstream detail"})

    settings = Settings("kodik-dummy", "t", db, None, "compat-dummy", BASE_URL)
    body = {"model": "a", "messages": [{"role": "user", "content": "Hi"}]}
    with TestClient(
        create_app(settings, httpx.MockTransport(handler)),
        headers={"Authorization": f"Bearer {add_key()}"},
    ) as client:
        response = client.post("/v1/chat/completions", json=body)

    assert response.status_code == 200
    assert response.headers["X-Gateway-Deployment"] == "d2"
    assert response.json()["choices"][0]["message"]["content"] == "Hi!"
    assert [(r.url.host, json.loads(r.content)["model"]) for r in sent] == [
        ("api.kodikrouter.ru", "p/m"),
        ("compat.test", "c/m"),
    ]
    assert sent[0].headers["Authorization"] == "Bearer kodik-dummy"
    assert sent[1].headers["Authorization"] == "Bearer compat-dummy"
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            (logged,) = session.scalars(select(RequestRow)).all()
            assert (logged.outcome, logged.deployment_id) == ("success", "d2")
            attempts = session.scalars(
                select(DeploymentAttempt).order_by(DeploymentAttempt.attempt_no)
            ).all()
            assert [(a.provider, a.deployment_id, a.outcome) for a in attempts] == [
                ("kodikrouter", "d1", "error"),
                ("openai-compat", "d2", "success"),
            ]
            assert attempts[0].upstream_status == 503
    finally:
        engine.dispose()
