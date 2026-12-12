import socket
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict

from app.config import Settings, load_serve_settings
from app.main import create_app

SETTINGS = Settings("upstream-test-key", "admin-test-token", Path("unused.db"))


def test_lifespan_opens_and_closes_upstream_client() -> None:
    app = create_app(SETTINGS)
    with TestClient(app):
        assert app.state.settings is SETTINGS
        assert not app.state.http.is_closed
    assert app.state.http.is_closed


@pytest.mark.parametrize("missing", ["KODIKROUTER_API_KEY", "GATEWAY_ADMIN_TOKEN"])
def test_serve_settings_name_the_missing_variable(
    missing: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    present = {"KODIKROUTER_API_KEY": "secret-upstream", "GATEWAY_ADMIN_TOKEN": "secret-admin"}
    for name in present:
        monkeypatch.delenv(name, raising=False)
    del present[missing]
    env_file = tmp_path / ".env"
    env_file.write_text("".join(f"{k}={v}\n" for k, v in present.items()))

    with pytest.raises(RuntimeError, match=missing) as error:
        load_serve_settings(env_file)
    assert "secret-" not in str(error.value)


def test_settings_repr_hides_secrets() -> None:
    assert "upstream-test-key" not in repr(SETTINGS)
    assert "admin-test-token" not in repr(SETTINGS)


def test_unknown_path_is_404_envelope_with_request_id(client: TestClient) -> None:
    response = client.get("/v1/nope")
    assert response.status_code == 404
    assert response.json() == {
        "error": {
            "message": "Not Found",
            "type": "invalid_request_error",
            "param": None,
            "code": None,
        }
    }
    assert len(response.headers["X-Request-ID"]) == 32


def test_validation_error_is_400_without_echoed_input(db: Path) -> None:
    app = create_app(Settings("k", "t", db))

    class Body(BaseModel):
        model_config = ConfigDict(extra="forbid")
        n: int

    @app.post("/probe")
    def probe(body: Body) -> None: ...

    with TestClient(app) as test_client:
        response = test_client.post("/probe", json={"n": "secret-input", "x": 1})
    error = response.json()["error"]
    assert response.status_code == 400
    assert (error["type"], error["code"], error["param"]) == (
        "invalid_request_error",
        "invalid_request_error",
        None,
    )
    assert "secret-input" not in response.text
    assert response.headers["X-Request-ID"]


def test_unhandled_error_is_500_envelope_with_request_id(db: Path) -> None:
    app = create_app(Settings("k", "t", db))

    @app.get("/boom")
    def boom() -> None:
        raise ValueError("secret-detail")

    with TestClient(app) as test_client:
        response = test_client.get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["type"] == "server_error"
    assert "secret-detail" not in response.text
    assert response.headers["X-Request-ID"]


def test_network_guard_blocks_non_loopback_and_allows_loopback() -> None:
    with pytest.raises(RuntimeError, match="Non-loopback"):
        socket.create_connection(("192.0.2.1", 9), timeout=1)
    with socket.create_server(("127.0.0.1", 0)) as server:
        with socket.create_connection(server.getsockname()):
            pass


def test_405_keeps_allow_header(db: Path, tmp_path: Path) -> None:
    app = create_app(Settings("k", "t", db), static_dir=tmp_path)

    @app.post("/probe")
    def probe() -> None: ...

    with TestClient(app) as test_client:
        response = test_client.get("/probe")
    assert response.status_code == 405
    assert response.headers["Allow"] == "POST"
    assert response.json()["error"]["message"] == "Method Not Allowed"


def test_unknown_field_name_is_not_echoed(db: Path) -> None:
    app = create_app(Settings("k", "t", db))

    class Body(BaseModel):
        model_config = ConfigDict(extra="forbid")
        n: int

    @app.post("/probe")
    def probe(body: Body) -> None: ...

    with TestClient(app) as test_client:
        response = test_client.post("/probe", json={"n": 1, "secret_field_name": 1})
    assert response.status_code == 400
    assert "secret_field_name" not in response.text
    assert "Extra inputs are not permitted" in response.json()["error"]["message"]
