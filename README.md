# LLM Gateway and Usage Console

An OpenAI-compatible FastAPI gateway that routes chat calls to KodikRouter deployments with ordered fallback, records every request and attempt with exact Decimal costs, and serves a React console for keys, a playground and usage.

Before pushing, run `make lint`, `make typecheck`, `make test` and `node scripts/checks/docs-check.mjs --strict`.

Optional: enable the commit-message and pre-push hooks with `node scripts/git/conventions.mjs install-hooks`.

Prerequisites: Python 3.11+ with `uv`, Node 22+ with npm, and `make`. Docker Compose arrives in M5.

## Quick start

```sh
cp .env.example .env      # then set KODIKROUTER_API_KEY
make install              # locked installs: uv sync --locked, npm ci --ignore-scripts
make start                # seeds, then serves the API on http://127.0.0.1:8000
```

`make start` runs `python -m app.seed` first: it applies the migrations, appends a generated `GATEWAY_ADMIN_TOKEN` to `.env` if absent, and creates a `demo` gateway key. New secrets are printed once; only the key's SHA-256 digest is stored. Re-running it changes nothing.

Lockfiles: after editing dependencies, re-lock with `cd backend && uv lock` or `cd frontend && npm install --ignore-scripts`, then commit `uv.lock` / `package-lock.json`.

Commands: `make dev` (API with reload and Vite), `make test` (offline backend and frontend tests), `make check` (lint, type checks, tests, production frontend build).

## Calling the API

```sh
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 50}'
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="gw_...")
print([m.id for m in client.models.list()])
reply = client.chat.completions.create(
    model="smart-chat", messages=[{"role": "user", "content": "Hello"}], max_tokens=50
)
print(reply.choices[0].message.content)
```

`model` is a catalog alias (`GET /v1/models`); the gateway sends the deployment's upstream model ID to KodikRouter. Every response has an `X-Request-ID` header; a successful completion also has `X-Gateway-Deployment`. Errors use the OpenAI envelope: 400 invalid request, 401 bad key, 404 unknown model, 504 upstream timeout, 502 upstream unreachable or invalid, and an upstream 4xx/5xx passed through with a generic message. M1 makes one non-streamed attempt; `stream: true` is rejected until M2, which adds fallback and usage recording.

**Unverified catalog.** `backend/catalog.json` has `"verified": false`: its upstream model IDs, prices and currency are placeholders until checked against KodikRouter with a real key, and the server logs a warning at startup.

Architecture, fault injection, storage and accounting policy land in this README during M2–M5.

## AI use

Claude Code (Anthropic) generated the initial project scaffolding: this README skeleton, CI and Git hook configuration, check scripts and agent instructions. The repository owner reviewed the output and performs every commit. Claude Code also wrote the M1 application code and tests from an owner-approved plan, one step per session; each step passed `make check` and a scoped review before the owner committed it. Tests mock all provider traffic; the live KodikRouter check is still pending.
