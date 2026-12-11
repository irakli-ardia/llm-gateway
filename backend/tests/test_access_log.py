import io
import json
import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.logging_setup import ACCESS_FIELDS, configure_access_log
from app.main import create_app

SETTINGS = Settings("upstream-secret", "admin-secret-token", Path("unused.db"))


def test_access_log_has_one_safe_line_per_request(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO, logger="app.access")
    with TestClient(create_app(SETTINGS)) as client:
        response = client.get(
            "/admin/keys?prompt=hello-secret-prompt",
            headers={"Authorization": "Bearer admin-secret-token"},
        )
    lines = [r.getMessage() for r in caplog.records if r.name == "app.access"]
    assert len(lines) == 1
    rid, method, path, status, latency = lines[0].split(" ")
    assert (rid, method, path, status) == (
        response.headers["X-Request-ID"],
        "GET",
        "/admin/keys",
        str(response.status_code),
    )
    assert latency.isdigit()
    assert "admin-secret-token" not in lines[0]
    assert "hello-secret-prompt" not in lines[0]


def test_json_format_emits_one_object_with_the_access_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LOG_FORMAT", "json")
    logger = logging.getLogger("app.access.json-test")
    configure_access_log(logger)
    stream = io.StringIO()
    handler = logger.handlers[0]
    assert isinstance(handler, logging.StreamHandler)
    handler.setStream(stream)
    logger.propagate = False
    logger.info("%s %s %s %d %d", "abc", "POST", "/v1/chat/completions", 200, 7)
    assert json.loads(stream.getvalue()) == {
        "request_id": "abc",
        "method": "POST",
        "path": "/v1/chat/completions",
        "status": 200,
        "latency_ms": 7,
    }


def test_json_access_line_from_a_real_request_has_no_secrets(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LOG_FORMAT", "json")
    access = logging.getLogger("app.access")
    saved = access.handlers[:]
    access.handlers.clear()  # re-create the handler under the JSON setting
    try:
        with TestClient(create_app(SETTINGS)) as client:
            client.get(
                "/admin/keys?prompt=hello-secret-prompt",
                headers={"Authorization": "Bearer admin-secret-token"},
            )
        line = capsys.readouterr().err.strip()
    finally:
        access.handlers[:] = saved
    record = json.loads(line)
    assert set(record) == set(ACCESS_FIELDS)
    assert record["path"] == "/admin/keys"
    assert "admin-secret-token" not in line
    assert "hello-secret-prompt" not in line
