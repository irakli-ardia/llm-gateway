"""Idempotent setup: admin token in `.env`, migrations, demo key. New secrets print once."""

import os
import secrets
from pathlib import Path

from alembic.command import upgrade
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import ENV_FILE, db_path, load_env
from app.db import make_engine
from app.keys.auth import new_key
from app.keys.models import GatewayKey

ALEMBIC_INI = Path(__file__).resolve().parents[1] / "alembic.ini"
DEMO_KEY_NAME = "demo"


def migrate(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    config = Config(ALEMBIC_INI)
    config.attributes["db_path"] = path
    upgrade(config, "head")


def append_env_line(env_file: Path, line: str) -> None:
    """Append without touching existing lines, adding a newline if the file lacks one."""
    existing = env_file.read_bytes() if env_file.is_file() else b""
    separator = "\n" if existing and not existing.endswith(b"\n") else ""
    # Owner-only: the file holds secrets. The O_CREAT mode sets only a new file; fchmod an old one.
    fd = os.open(env_file, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(f"{separator}{line}\n")


def seed(env_file: Path = ENV_FILE) -> None:
    env = load_env(env_file)
    if not env.get("GATEWAY_ADMIN_TOKEN"):
        token = secrets.token_urlsafe(32)
        append_env_line(env_file, f"GATEWAY_ADMIN_TOKEN={token}")
        print(f"New admin token (saved to {env_file}, shown once): {token}")

    path = db_path(env)
    migrate(path)
    secret = None
    engine = make_engine(path)
    try:
        with Session(engine) as session, session.begin():
            demo = select(GatewayKey).where(GatewayKey.name == DEMO_KEY_NAME)
            if session.scalars(demo).first() is None:
                secret, prefix, digest = new_key()
                session.add(GatewayKey(name=DEMO_KEY_NAME, prefix=prefix, key_hash=digest))
    finally:
        engine.dispose()
    if secret:  # printed only after the commit, so a shown key is always a stored one
        print(f"New demo gateway key (shown once): {secret}")
    print(f"Database ready: {path}")


if __name__ == "__main__":
    seed()
