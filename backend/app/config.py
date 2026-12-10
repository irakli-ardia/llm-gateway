"""One root `.env` and one DB-path resolver, shared by the seed, Alembic and the app."""

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ENV_FILE = ROOT / ".env"
DEFAULT_DB_PATH = "backend/data/gateway.db"
SERVE_REQUIRED = ("KODIKROUTER_API_KEY", "GATEWAY_ADMIN_TOKEN")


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
class Settings:
    kodikrouter_api_key: str = field(repr=False)
    admin_token: str = field(repr=False)
    db_path: Path


def load_serve_settings(env_file: Path = ENV_FILE) -> Settings:
    """Fail fast naming any missing variable, never printing a value."""
    env = load_env(env_file)
    missing = [name for name in SERVE_REQUIRED if not env.get(name)]
    if missing:
        raise RuntimeError(f"Missing required environment variable(s): {', '.join(missing)}")
    return Settings(env["KODIKROUTER_API_KEY"], env["GATEWAY_ADMIN_TOKEN"], db_path(env))
