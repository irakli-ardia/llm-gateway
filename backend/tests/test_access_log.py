import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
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
