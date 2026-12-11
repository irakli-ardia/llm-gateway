import ipaddress
import socket
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.chat.catalog import Catalog, load_catalog
from app.config import Settings
from app.db import make_engine
from app.keys.auth import new_key
from app.keys.models import GatewayKey
from app.main import create_app
from app.seed import migrate

TEST_CATALOG = Path(__file__).parent / "fixtures" / "catalog.json"


@pytest.fixture(autouse=True)
def fixed_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    """Routing, cost and budget tests run on fixed, distinct nonzero prices: the default catalog
    is the fixture. Modules that imported load_catalog at import time (test_catalog.py) keep the
    real function, which is how the shipped catalog and production startup stay covered."""

    def fixed(path: Path = TEST_CATALOG) -> Catalog:
        return load_catalog(path)

    monkeypatch.setattr("app.main.load_catalog", fixed)
    monkeypatch.setattr("app.chat.catalog.load_catalog", fixed)


def _loopback(address: Any) -> bool:
    if isinstance(address, str | bytes):  # AF_UNIX path
        return True
    host = address[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def block_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Provider traffic is mocked and also blocked: any non-loopback connect fails loudly."""
    real_connect = socket.socket.connect

    def guarded(self: socket.socket, address: Any) -> None:
        if not _loopback(address):
            raise RuntimeError(f"Non-loopback connection blocked in tests: {address!r}")
        real_connect(self, address)

    monkeypatch.setattr(socket.socket, "connect", guarded)


@pytest.fixture
def db(tmp_path: Path) -> Path:
    path = tmp_path / "gateway.db"
    migrate(path)
    return path


def _add_key(db: Path, revoked: bool = False) -> str:
    secret, prefix, digest = new_key()
    engine = make_engine(db)
    try:
        with Session(engine) as session, session.begin():
            revoked_at = datetime.now(UTC) if revoked else None
            session.add(GatewayKey(name="t", prefix=prefix, key_hash=digest, revoked_at=revoked_at))
    finally:
        engine.dispose()
    return secret


@pytest.fixture
def add_key(db: Path) -> Callable[..., str]:
    """Insert a gateway key into the test DB; returns its secret."""
    return lambda revoked=False: _add_key(db, revoked)


@pytest.fixture
def client(db: Path) -> Iterator[TestClient]:
    with TestClient(create_app(Settings("upstream-test-key", "admin-test-token", db))) as c:
        yield c
