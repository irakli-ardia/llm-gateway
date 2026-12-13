"""One root `.env` and one DB-path resolver, shared by the seed, Alembic and the app."""

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"
DEFAULT_DB_PATH = "backend/data/gateway.db"
SERVE_REQUIRED = ("KODIKROUTER_API_KEY", "GATEWAY_ADMIN_TOKEN")
MIN_ADMIN_TOKEN_LENGTH = 32
MAX_BODY_BYTES = 8 * 1024 * 1024  # whole request body, any route, counted from the wire


def load_env(env_file: Path = ENV_FILE) -> dict[str, str]:
    """Parse `KEY=VALUE` lines; values already in the process environment win."""
    values: dict[str, str] = {}
    if env_file.is_file():
        for raw in env_file.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key.strip()] = value
    return {**values, **os.environ}


def db_path(env: dict[str, str]) -> Path:
    path = Path(env.get("GATEWAY_DB_PATH") or DEFAULT_DB_PATH)
    return path if path.is_absolute() else ROOT / path


@dataclass(frozen=True)
class Fault:
    """`GATEWAY_FAULT`: the router fails this deployment with `status` (None = timeout)."""

    deployment_id: str
    status: int | None


def parse_fault(value: str) -> Fault | None:
    if not value:
        return None
    deployment_id, _, failure = value.rpartition(":")
    if deployment_id and failure == "timeout":
        return Fault(deployment_id, None)
    if deployment_id and re.fullmatch(r"[0-9]{3}", failure) and 400 <= int(failure) <= 599:
        return Fault(deployment_id, int(failure))
    raise RuntimeError("GATEWAY_FAULT must be <deployment-id>:<status 400-599 or timeout>")


@dataclass(frozen=True)
class Settings:
    kodikrouter_api_key: str = field(repr=False)
    admin_token: str = field(repr=False)
    db_path: Path
    fault: Fault | None = None
    openai_compat_api_key: str = field(default="", repr=False)
    openai_compat_base_url: str = ""
    max_body_bytes: int = MAX_BODY_BYTES


def load_serve_settings(env_file: Path = ENV_FILE) -> Settings:
    """Fail fast naming any missing variable, never printing a value."""
    env = load_env(env_file)
    missing = [name for name in SERVE_REQUIRED if not env.get(name)]
    if missing:
        raise RuntimeError(f"Missing required environment variable(s): {', '.join(missing)}")
    fault = parse_fault(env.get("GATEWAY_FAULT", ""))
    if len(env["GATEWAY_ADMIN_TOKEN"]) < MIN_ADMIN_TOKEN_LENGTH:
        raise RuntimeError(
            f"GATEWAY_ADMIN_TOKEN must be at least {MIN_ADMIN_TOKEN_LENGTH} characters."
        )
    return Settings(
        env["KODIKROUTER_API_KEY"],
        env["GATEWAY_ADMIN_TOKEN"],
        db_path(env),
        fault,
        env.get("OPENAI_COMPAT_API_KEY", ""),
        env.get("OPENAI_COMPAT_BASE_URL", ""),
    )
