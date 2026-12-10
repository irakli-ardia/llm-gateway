import hashlib
import secrets

PREFIX_LENGTH = 10  # "gw_" plus 7 characters: enough to recognise a key, useless to use it


def key_digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def new_key() -> tuple[str, str, str]:
    """Return (secret, display prefix, digest); only the prefix and digest are stored."""
    secret = "gw_" + secrets.token_urlsafe(32)
    return secret, secret[:PREFIX_LENGTH], key_digest(secret)
