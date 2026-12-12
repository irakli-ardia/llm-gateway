from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

SETTINGS = Settings("upstream-test-key", "admin-test-token", Path("unused.db"))


def _client(static_dir: Path) -> TestClient:
    return TestClient(create_app(SETTINGS, static_dir=static_dir))


def test_serves_index_at_root_when_built(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("<title>console</title>")
    with _client(tmp_path) as client:
        response = client.get("/")
    assert response.status_code == 200
    assert "<title>console</title>" in response.text


def test_no_mount_without_index(tmp_path: Path) -> None:
    with _client(tmp_path) as client:
        assert client.get("/").status_code == 404


def test_unknown_api_paths_keep_the_json_envelope(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("x")
    with _client(tmp_path) as client:
        for path in ("/v1/nope", "/admin/nope"):
            response = client.get(path)
            assert response.status_code == 404
            assert response.headers["content-type"].startswith("application/json")
            assert response.json()["error"]["type"]


def test_wrong_method_on_known_api_path_is_405_with_allow(tmp_path: Path) -> None:
    (tmp_path / "index.html").write_text("x")
    with _client(tmp_path) as client:
        response = client.get("/v1/chat/completions")
        assert response.status_code == 405
        assert response.headers["Allow"] == "POST"
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["error"]["message"] == "Method Not Allowed"
        # Unknown paths stay 404 and the frontend is still served.
        assert client.get("/v1/nope").status_code == 404
        assert client.get("/").status_code == 200
