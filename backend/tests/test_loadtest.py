import importlib.util
from datetime import date
from pathlib import Path
from types import ModuleType

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import ROOT


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("loadtest", ROOT / "scripts" / "loadtest.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


loadtest = _load()
TOKEN = "t" * 32
ADMIN = {"Authorization": f"Bearer {TOKEN}"}


def test_report_matches_the_ledger(tmp_path: Path) -> None:
    with TestClient(loadtest.mock_app(tmp_path / "l.db", TOKEN)) as client:
        report = loadtest.run(client, ADMIN, 12, 3)
        assert report["sent"] == 12 and report["errors"] == {}
        assert report["ledger"]["requests"] == 12
        assert set(report["latency_ms"]) == {50, 95, 99}


def test_the_harness_cannot_reach_a_real_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Over a real loopback server, no completion may leave through a real httpx transport."""

    async def forbidden(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"real transport used for {request.url}")

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", forbidden)
    app = loadtest.mock_app(tmp_path / "l.db", TOKEN)
    with loadtest.serve(app) as url:
        assert url.startswith("http://127.0.0.1:")
        with httpx.Client(base_url=url, trust_env=False) as client:
            report = loadtest.run(client, ADMIN, 8, 2)
        assert type(app.state.http._transport) is httpx.MockTransport
    assert report["errors"] == {} and report["ledger"]["requests"] == 8


def test_a_non_json_response_is_a_concise_error() -> None:
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="<html>"))
    with httpx.Client(base_url="http://127.0.0.1", transport=transport, trust_env=False) as client:
        with pytest.raises(SystemExit, match="HTTP 200") as caught:
            loadtest.run(client, ADMIN, 2, 1)
    assert "<html>" not in str(caught.value)


def test_a_ledger_mismatch_fails() -> None:
    def stub(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/admin/keys":
            return httpx.Response(201, json={"id": 1, "secret": "s"})
        if request.url.path == "/admin/usage":
            return httpx.Response(200, json={"totals": {"requests": 2, "in_flight": 0}})
        return httpx.Response(200, json={})

    with httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(stub), trust_env=False
    ) as client:
        with pytest.raises(SystemExit, match="Ledger mismatch"):
            loadtest.run(client, ADMIN, 3, 1)


def _stub_client(
    totals: dict[str, object] | None = None,
    keys: dict[str, object] | None = None,
    seen: list[dict[str, str]] | None = None,
) -> httpx.Client:
    def stub(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/admin/keys":
            return httpx.Response(201, json=keys or {"id": 1, "secret": "s"})
        if request.url.path == "/admin/usage":
            if seen is not None:
                seen.append(dict(request.url.params))
            return httpx.Response(
                200, json={"totals": {"requests": 3, "in_flight": 0} if totals is None else totals}
            )
        return httpx.Response(200, json={})

    return httpx.Client(
        base_url="http://127.0.0.1", transport=httpx.MockTransport(stub), trust_env=False
    )


def test_a_run_crossing_utc_midnight_queries_both_days(monkeypatch: pytest.MonkeyPatch) -> None:
    days = iter([date(2026, 12, 31), date(2027, 1, 1)])
    monkeypatch.setattr(loadtest, "_today", lambda: next(days))
    seen: list[dict[str, str]] = []
    with _stub_client(seen=seen) as client:
        assert loadtest.run(client, ADMIN, 3, 1)["ledger"]["requests"] == 3
    assert seen == [{"key_id": "1", "from": "2026-12-31", "to": "2027-01-01"}]


def test_a_nonzero_in_flight_total_fails() -> None:
    with _stub_client({"requests": 3, "in_flight": 1}) as client:
        with pytest.raises(SystemExit, match="Ledger mismatch"):
            loadtest.run(client, ADMIN, 3, 1)


@pytest.mark.parametrize(
    ("totals", "keys"),
    [({}, None), ({"requests": "3", "in_flight": 0}, None), (None, {"secret": "s"})],
)
def test_a_malformed_response_is_a_concise_error(
    totals: dict[str, object] | None, keys: dict[str, object] | None
) -> None:
    with _stub_client(totals, keys) as client:
        with pytest.raises(SystemExit, match="Malformed response"):
            loadtest.run(client, ADMIN, 3, 1)


def test_main_exits_non_zero_when_a_chat_fails_and_still_reports(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(loadtest, "BODY", {"model": "no-such-alias", "messages": []})
    assert loadtest.main(["--requests", "3", "--concurrency", "1"]) == 1
    out = capsys.readouterr()
    assert "errors {400: 3}" in out.out and "FAILED" in out.err


def test_main_clients_ignore_proxy_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    kwargs: list[dict[str, object]] = []

    class Spy(httpx.Client):
        def __init__(self, **kw: object) -> None:
            kwargs.append(kw)
            super().__init__(**kw)  # type: ignore[arg-type]  # forwarding the recorded kwargs

    monkeypatch.setattr(httpx, "Client", Spy)
    assert loadtest.main(["--requests", "2", "--concurrency", "1"]) == 0
    assert kwargs and all(kw["trust_env"] is False for kw in kwargs)
