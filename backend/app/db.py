from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import ConnectionPoolEntry


class Base(DeclarativeBase):
    pass


def make_engine(path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{path}")

    @event.listens_for(engine, "connect")
    def enforce_foreign_keys(conn: DBAPIConnection, _record: ConnectionPoolEntry) -> None:
        conn.execute("PRAGMA foreign_keys=ON")  # SQLite ignores FKs by default
        conn.execute("PRAGMA journal_mode=WAL")  # an open usage read must not block ledger writes
        conn.execute("PRAGMA busy_timeout=5000")  # explicit: wait 5 s for a competing writer

    return engine


def iso_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:  # SQLite drops the offset; every stored timestamp is UTC
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")
