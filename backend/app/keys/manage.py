"""Gateway key management: plain sync functions, one short transaction each (call off the loop)."""

from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from app.keys.auth import new_key
from app.keys.models import GatewayKey, utcnow


def create_key(engine: Engine, name: str) -> tuple[GatewayKey, str]:
    """Store a new key and return it with its secret; only the prefix and digest are stored."""
    secret, prefix, digest = new_key()
    key = GatewayKey(name=name, prefix=prefix, key_hash=digest, created_at=utcnow())
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add(key)
    return key, secret


def list_keys(engine: Engine) -> list[GatewayKey]:
    with Session(engine) as session:
        query = select(GatewayKey).order_by(GatewayKey.created_at.desc(), GatewayKey.id.desc())
        return list(session.scalars(query))


def revoke_key(engine: Engine, key_id: int) -> GatewayKey | None:
    """Set `revoked_at` once; revoking again leaves the row unchanged. None if there is no key."""
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.execute(
            update(GatewayKey)
            .where(GatewayKey.id == key_id, GatewayKey.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        return session.get(GatewayKey, key_id)
