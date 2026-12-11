import re
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import load_serve_settings
from app.db import make_engine
from app.keys.auth import key_digest
from app.keys.models import GatewayKey
from app.main import create_app
from app.seed import migrate, seed
from app.usage.models import ChatRequest

DEMO_KEY_LINE = r"demo gateway key \(shown once\): (gw_\S+)"
ENV_NAMES = ("GATEWAY_ADMIN_TOKEN", "GATEWAY_DB_PATH", "KODIKROUTER_API_KEY")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


def demo_keys(db: Path) -> list[GatewayKey]:
    engine = make_engine(db)
    try:
        with Session(engine) as session:
            return list(session.scalars(select(GatewayKey).where(GatewayKey.name == "demo")))
    finally:
        engine.dispose()


def admin_token_lines(env_file: Path) -> list[str]:
    lines = env_file.read_text().splitlines()
    return [line for line in lines if line.startswith("GATEWAY_ADMIN_TOKEN=")]


def test_migrate_creates_gateway_keys_on_empty_db(tmp_path: Path) -> None:
    db = tmp_path / "nested" / "gw.db"
    migrate(db)
    engine = make_engine(db)
    try:
        inspector = inspect(engine)
        assert {"gateway_keys", "alembic_version"} <= set(inspector.get_table_names())
        unique = inspector.get_unique_constraints("gateway_keys")
        assert [c["column_names"] for c in unique] == [["key_hash"]]
    finally:
        engine.dispose()


def test_dangling_key_id_is_rejected(tmp_path: Path) -> None:
    db = tmp_path / "gw.db"
    migrate(db)
    engine = make_engine(db)
    try:
        with Session(engine) as session, pytest.raises(IntegrityError):
            session.add(ChatRequest(id="r1", key_id=999, started_at=datetime.now(UTC)))
            session.commit()
    finally:
        engine.dispose()


def test_seed_twice_is_idempotent_and_prints_secrets_once(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "gw.db"
    env_file = tmp_path / ".env"
    original = f"# keep me\nFOO=bar\nGATEWAY_DB_PATH={db}"  # no trailing newline on purpose
    env_file.write_text(original)

    seed(env_file)  # KODIKROUTER_API_KEY is unset: the seed must not need it
    first = capsys.readouterr().out
    [token_line] = admin_token_lines(env_file)
    token = token_line.partition("=")[2]
    [demo_secret] = re.findall(DEMO_KEY_LINE, first)

    seed(env_file)
    second = capsys.readouterr().out

    assert env_file.read_text() == f"{original}\n{token_line}\n"
    assert token in first and token not in second
    assert re.findall(DEMO_KEY_LINE, second) == []
    [demo] = demo_keys(db)
    assert demo.key_hash == key_digest(demo_secret)
    assert demo_secret.startswith(demo.prefix)


def test_seed_keeps_process_env_values(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(f"GATEWAY_DB_PATH={tmp_path / 'file.db'}\n")
    monkeypatch.setenv("GATEWAY_DB_PATH", str(tmp_path / "process.db"))
    monkeypatch.setenv("GATEWAY_ADMIN_TOKEN", "process-admin-token")

    seed(env_file)

    assert (tmp_path / "process.db").is_file()
    assert not (tmp_path / "file.db").exists()
    assert admin_token_lines(env_file) == []
    assert "process-admin-token" not in capsys.readouterr().out


@pytest.mark.parametrize("exists", [False, True])
def test_seed_writes_env_file_owner_only(
    exists: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_file = tmp_path / ".env"
    if exists:
        env_file.write_text("FOO=bar\n")
        env_file.chmod(0o644)
    monkeypatch.setenv("GATEWAY_DB_PATH", str(tmp_path / "gw.db"))

    seed(env_file)

    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    assert len(admin_token_lines(env_file)) == 1


def test_custom_db_path_is_shared_by_seed_and_serve_settings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    db = tmp_path / "custom" / "gateway.db"
    env_file = tmp_path / ".env"
    env_file.write_text(f"KODIKROUTER_API_KEY=upstream\nGATEWAY_DB_PATH={db}\n")

    seed(env_file)
    [demo_secret] = re.findall(DEMO_KEY_LINE, capsys.readouterr().out)
    settings = load_serve_settings(env_file)

    assert db.is_file()
    assert settings.db_path == db
    assert [settings.admin_token] == [
        line.partition("=")[2] for line in admin_token_lines(env_file)
    ]
    [demo] = demo_keys(settings.db_path)
    assert demo.key_hash == key_digest(demo_secret)
    with TestClient(create_app(settings)) as client:
        response = client.get("/v1/models", headers={"Authorization": f"Bearer {demo_secret}"})
    assert response.status_code == 200
