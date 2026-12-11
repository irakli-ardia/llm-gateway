# Clean-clone rehearsal report

Date: 2026-12-11. Commit rehearsed: `1994bce`. The rehearsal ran in a fresh clone, and the original checkout, its `.env` and `backend/data` were not touched. No live or paid call was made.

The `m5-reviewer-rehearsal` plan ledger is incomplete: its step 4 is still `pending` and the rehearsal below is not recorded in it. This report is the record of what ran.

## Verified

| Check | Command or action | Outcome |
| --- | --- | --- |
| Full check | `make check` | passed: ruff, mypy (46 files), 180 backend tests, 38 frontend tests, frontend build |
| Docs check | `node scripts/checks/docs-check.mjs --strict` | passed in the clone, with the skipped checks listed below |
| Local start | `make start` from an empty database with a placeholder key | migrated and seeded; `/` returned 200; `/v1/models` returned 401; `/admin/keys` returned 401 |
| Access log | read the log lines from the local start | each line shows request ID, method, path, status and latency only |
| Docker start | `make docker-start` (macOS) with an empty `backend/data` | built and started; seed output printed on the terminal; `docker compose logs` has no token or key lines; `/` returned 200; `/v1/models` returned 401 |
| Container user | `exec id` in the container | the host user ID (501), not root |
| Image contents | inspect the bare image | no `.env` and no `*.db` |
| Restart | `down`, then `up` | the database is kept (same hash) |
| Volume removal | `down -v` | `backend/data/gateway.db` is kept, as the README Reset table says |
| Re-seed | delete `backend/data/`, then start | a new demo key is printed and no admin token |
| Fallback in the console | mock launcher with `GATEWAY_FAULT=smart-chat-primary:503`, driven in a browser: console login, key creation, Usage screen | a chat request returned 200 with `X-Gateway-Deployment: smart-chat-fallback`; there were 2 attempts (primary 503 injected, fallback 200 priced 0.0000072); the Usage screen showed the request, the provider error rates and the cost |

The mock launcher serves a canned upstream, not KodikRouter.

## Not run

- Linux. Docker was checked on macOS only.
- Network-off. The rehearsal did not run with the network disabled.
- Playground driven in the browser. The chat request in the fallback check was sent with curl.
- Deleting the `GATEWAY_ADMIN_TOKEN=` line from the clone's `.env` and re-seeding. The sandbox denied `.env` edits.

None of these four is claimed as passing.

## Skipped by docs-check in the clone

`docs-check --strict` passed, but it reported these checks as not run because their files are absent from a clone:

- size budgets
- skills index
- dependency docs
