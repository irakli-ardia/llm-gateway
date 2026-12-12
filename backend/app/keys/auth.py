import hashlib
import secrets

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.errors import GatewayError
from app.keys.models import GatewayKey, utcnow
from app.keys.throttle import client_ip, throttle_for

PREFIX_LENGTH = 10  # "gw_" plus 7 characters: enough to recognise a key, useless to use it


def key_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_key() -> tuple[str, str, str]:
    """Return (secret, display prefix, digest); only the prefix and digest are stored."""
    secret = "gw_" + secrets.token_urlsafe(32)
    return secret, secret[:PREFIX_LENGTH], key_digest(secret)


def _reject(request: Request, code: str, message: str) -> GatewayError:
    """Throttle a wrong credential (429 once the address is locked), else count it and 401."""
    throttle, ip = throttle_for(request.app), client_ip(request)
    throttle.check(ip)
    throttle.record_failure(ip)
    return GatewayError(401, code, message)


def require_gateway_key(request: Request) -> int:
    """Sync on purpose (runs in the threadpool); the transaction ends before any provider call."""
    invalid = ("invalid_api_key", "Missing or invalid gateway API key.")
    scheme, _, secret = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not secret.strip():
        raise _reject(request, *invalid)
    with Session(request.app.state.engine) as session, session.begin():
        key = session.scalars(
            select(GatewayKey).where(GatewayKey.key_hash == key_digest(secret.strip()))
        ).first()
        if key is None or key.revoked_at is not None:
            raise _reject(request, *invalid)
        key.last_used_at = utcnow()
        request.state.key_id = key.id  # a rejected ledger row (e.g. 400) still names the key
        request.state.authenticated = True  # only here: unauthenticated rejections are counted
        return key.id


def require_admin(request: Request) -> None:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    expected: str = request.app.state.settings.admin_token
    # Constant-time comparison, so response timing does not reveal how much of the token matched.
    if scheme.lower() != "bearer" or not secrets.compare_digest(
        token.strip().encode(), expected.encode()
    ):
        raise _reject(request, "invalid_admin_token", "Missing or invalid admin token.")
