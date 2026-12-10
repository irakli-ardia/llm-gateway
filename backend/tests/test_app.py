from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
