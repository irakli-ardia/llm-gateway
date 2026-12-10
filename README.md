# LLM Gateway and Usage Console

An OpenAI-compatible FastAPI gateway that routes chat calls to KodikRouter deployments with ordered fallback, records every request and attempt with exact Decimal costs, and serves a React console for keys, a playground and usage.

Install with `make install`; run with `make dev`.
Before pushing, run `make lint`, `make typecheck`, `make test` and `node scripts/checks/docs-check.mjs --strict`.

Optional: enable the commit-message and pre-push hooks with `node scripts/git/conventions.mjs install-hooks`.

Prerequisites (planned, M1): Python 3.11+ with `uv`, Node 22+ with npm, Docker Compose, and `make`.
Copy `.env.example` to `.env` and set `KODIKROUTER_API_KEY`; `make start` seeds the admin token and a demo gateway key (planned, M5).
Commands: `make start` (one-command startup), `make test` (offline backend and frontend tests), `make check` (lint, type checks, tests, production frontend build).

Full setup, curl and OpenAI Python SDK examples, fault injection, architecture, storage and accounting policy land in this README during M1–M5.

## AI use

Claude Code (Anthropic) generated the initial project scaffolding: this README skeleton, CI and Git hook configuration, check scripts and agent instructions. The repository owner reviewed the output and performs every commit. This note will be updated with how AI was used and verified for the application code.
