# LLM Gateway and Usage Console

An OpenAI-compatible FastAPI gateway that routes chat calls to KodikRouter deployments with ordered fallback, records authenticated chat requests and deployment attempts with exact Decimal costs, counts pre-authentication rejections, and serves a React console for keys, a playground and usage.

Before pushing, run `make lint`, `make typecheck`, `make test` and `node scripts/checks/docs-check.mjs --strict`.

Optional: enable the commit-message and pre-push hooks with `node scripts/git/conventions.mjs install-hooks`.

Prerequisites: Python 3.11+ with `uv`, Node 22+ with npm, and `make`. Docker with Compose is needed only for the Docker path below.

## Architecture and request flow

One FastAPI process serves the API and the built React console on one origin. Chain: handler → router → provider adapter (the only KodikRouter-specific code); recorder → SQLite (Alembic only) → admin API → console.

1. **Request flow.** Authenticate the gateway key (SHA-256 digest lookup), resolve the alias to ordered deployments, open the request row, try each eligible deployment at most once (a strategy may reorder them and the circuit breaker may skip one). Fallback only on timeout, 429, 502, 503 or 504, and only before any output goes downstream. Responses carry `X-Gateway-Deployment` and `X-Request-ID`. For streams the router reads the first upstream chunk before committing headers, so a failure there can still fall back.
2. **Accounting.** One request row and N attempt rows. An attempt copies its price snapshot, so catalog edits never rewrite history. Cost is a pure `Decimal` function stored as TEXT. Missing usage stays null, never zero, and shows as incomplete beside the known totals. The request is finalized once.
3. **Failure handling.** OpenAI-shaped errors. After a stream commits, the router never switches models; it sends a sanitized SSE error and records the failure with usage only as reported. A client Stop records `cancelled`. Secrets, prompts and outputs are never logged; the access log has one line per request (`request_id method path status latency_ms`) with no headers, query string or bodies.
4. **Deployment.** `make start` locally or `make docker-start` with Compose; both migrate and seed first.

## Quick start

```sh
cp .env.example .env      # then set KODIKROUTER_API_KEY
make install              # locked installs: uv sync --locked, npm ci --ignore-scripts
make start                # builds the console, seeds, then serves API and console on http://127.0.0.1:8000
```

`make start` runs `npm run build`, then `python -m app.seed`: it applies the migrations, appends a generated `GATEWAY_ADMIN_TOKEN` to `.env` if absent, and creates a `demo` gateway key. New secrets are printed once; only the key's SHA-256 digest is stored. Re-running it changes nothing.

Lockfiles: after editing dependencies, re-lock with `cd backend && uv lock` or `cd frontend && npm install --ignore-scripts`, then commit `uv.lock` / `package-lock.json`.

Commands: `make dev` (API with reload and Vite), `make test` (offline backend and frontend tests), `make check` (lint, type checks, tests, production frontend build).

## Docker Compose path

```sh
cp .env.example .env      # then set KODIKROUTER_API_KEY
make docker-start         # seeds in a throwaway container (secrets print once), then `docker compose up`
```

Second to `make start`, which stays the local path. The image builds the console with Node 22 and runs the API on Python 3.12 slim as your host user (`HOST_UID`/`HOST_GID`, set by the make target) so `.env` and `backend/data/` stay host-owned. The port is published on `127.0.0.1:8000` only. The seed container is removed after it runs, so the secrets are not in `docker compose logs`. Run Compose through `make docker-start`: plain `docker compose` without `HOST_UID`/`HOST_GID` has no valid user. After code changes run `docker compose build` first, or the old image is reused. `make docker-start` also tightens `.env` to mode 600.

Checked only on macOS. Linux file ownership is unverified.

### Reset

The database lives in `backend/data/` (a bind directory); the admin token lives in the host `.env`, which Docker never owns.

| Command | Database and demo key | Admin token in `.env` |
| --- | --- | --- |
| `docker compose down` / `up` | persist | persists |
| `docker compose down -v` | kept (bind directory, not a volume) | persists |
| Full reset | delete `backend/data/` | delete the `GATEWAY_ADMIN_TOKEN=` line |

After deleting `backend/data/` and re-seeding, the database is new and a new demo key prints; the admin token is unchanged and does not print unless you also removed its line.

## Calling the API

```sh
curl http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 512}'
```

```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8000/v1", api_key="gw_...")
print([m.id for m in client.models.list()])
reply = client.chat.completions.create(
    model="smart-chat", messages=[{"role": "user", "content": "Hello"}], max_tokens=512
)
print(reply.choices[0].message.content)
```

`model` is a catalog alias (`GET /v1/models`); the gateway sends the deployment's upstream model ID to KodikRouter. Every response has an `X-Request-ID` header; a successful completion and every started stream also have `X-Gateway-Deployment`, naming the deployment that answered.

### Streaming

```sh
curl -N http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 512,
       "stream": true, "stream_options": {"include_usage": true}}'
```

```python
stream = client.chat.completions.create(
    model="smart-chat", messages=[{"role": "user", "content": "Hello"}], max_tokens=512,
    stream=True, stream_options={"include_usage": True},
)
for chunk in stream:
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="")
    elif chunk.usage:
        print("\n", chunk.usage)
```

The response is `text/event-stream` with `Cache-Control: no-cache`, ending in `data: [DONE]`. A final usage-only chunk (`choices: []`) is sent only when `stream_options.include_usage` is true; the gateway always asks KodikRouter for usage so it can record it. `stream_options` without `stream: true` is a 400.

### Fallback and errors

Each alias lists its deployments in order (`backend/catalog.json`). The router tries each eligible deployment at most once, using the alias strategy and circuit-breaker state, and moves to the next only on an eligible failure before any output was sent. Once a stream's first chunk is relayed it is committed: no fallback after that. When every deployment fails, the last mapped error is returned. Errors use the OpenAI envelope with a generic message; upstream bodies are never passed on.

| Upstream failure | Gateway status / `code` | Falls back |
| --- | --- | --- |
| timeout | 504 `upstream_timeout` | yes |
| connection error; stream ended without `[DONE]` before its first chunk | 502 `upstream_unavailable` | no |
| HTTP or error event 429, 502, 503, 504 | same status, `upstream_error` | yes |
| HTTP or error event 401, 403 (KodikRouter rejected the gateway's key) | 502 `upstream_auth_failed` | no |
| HTTP or error event 400, 402, 404, 500 or any other status ≥ 400 | same status, `upstream_error` | no |
| invalid JSON or shape, 1xx/3xx, error event without a usable code, `[DONE]` before any chunk | 502 `upstream_bad_response` | no |

Gateway-side errors: 400 invalid request, 401 bad gateway key, 404 unknown model, 413 `request_too_large`. A failure after a stream has committed keeps the text already sent, ends with one `data: {"error": {...}}` frame and no `[DONE]`; the HTTP status stays 200.

### Request body limit

Every HTTP request body is limited to 8 MiB (8,388,608 bytes) in total, on every route, in addition to the per-field limits. The gateway counts the bytes it receives, so a missing or false `Content-Length` does not help: a declared length over the limit is refused before any body is read, and a streamed (chunked) body is cut off at the first chunk that crosses it. The answer is a JSON `413` error with `code` `request_too_large` and `Connection: close`, with an `X-Request-ID` and an access-log line, before JSON parsing, authentication or any upstream call. Compatibility: a request body of exactly 8 MiB passes; clients that sent larger bodies (the field limits alone allowed far more) now get a 413. The limit is a constant (`MAX_BODY_BYTES` in `backend/app/config.py`), not an environment setting. An oversized chat body is counted under `other` in the rejection counters, not stored as a row.

### Fault injection demo

`GATEWAY_FAULT=<deployment-id>:<status 400-599 or timeout>` makes the router fail that deployment just before calling it, so nothing is sent upstream. It is read at startup from the process environment or `.env`; an invalid value or unknown deployment stops startup, and an active fault logs one warning. Restart to toggle it.

```sh
GATEWAY_FAULT=smart-chat-primary:503 make start      # on: the primary always "returns" 503
# observe, in a second terminal (GATEWAY_KEY = the key the seed printed):
curl -si http://127.0.0.1:8000/v1/chat/completions \
  -H "Authorization: Bearer $GATEWAY_KEY" -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "Hello"}], "max_tokens": 512}' \
  | grep -i x-gateway-deployment                        # X-Gateway-Deployment: smart-chat-fallback
# needs the sqlite3 command-line tool (not installed by `make install`)
sqlite3 backend/data/gateway.db \
  "select attempt_no, deployment_id, upstream_status, outcome, injected, cost
   from deployment_attempts order by id desc limit 2"
# off: stop the server (Ctrl-C) and run `make start` without GATEWAY_FAULT
```

The request row is `success` with HTTP 200; attempt 1 is the injected 503 (`injected = 1`, 0/0 tokens, zero cost), attempt 2 is the fallback, priced from its own catalog entry.

## Operator console

`make dev` serves the API and the Vite console (Vite proxies `/admin` and `/v1`). The console has three tabs.

- **Keys**: paste `GATEWAY_ADMIN_TOKEN` at the gate. Create a key (the `gw_…` secret is shown once, with Copy and Dismiss), list keys (revoked ones included), see held/unreconciled budget, and revoke after an inline confirmation. Revocation applies on the key's next call.
- **Playground**: paste a gateway key (kept in the screen's state only), load the models, send a streamed or non-streamed chat call. Deltas appear as they arrive. **Stop** aborts the fetch, which exercises the cancellation path: the text received so far is kept, and the request is recorded as `cancelled`. After the call, the panel shows the recorded provider, deployment, tokens, cost, latency and attempts for that `X-Request-ID`. Finalization after Stop is asynchronous, so the panel may say "not finished yet" until you press Refresh. A Stop before the response headers arrive shows no detail. A usage label tells apart complete usage, partial usage and usage not reported.
- **Usage**: filters (UTC start and end dates, both included; default is today and the previous six days; at most 366 days), key, model and group by day, model or key. It shows total tiles (requests, in-flight, incomplete usage, tokens, cost), a separate estimated-cost tile, deployment health, a daily-requests chart with a data-table alternative, a group table when grouped by model (the 50 busiest aliases, then an "Other (M models)" row) or key, per-provider error rates (failed attempts over failed plus successful; cancelled attempts are excluded) and the recent requests with Load more. Loading, empty, error (with Retry) and success states are shown. A cost with no known usage shows as unknown, never zero.

Credentials: the admin token lives in React memory only, so a reload asks for it again, and any admin 401 returns to the gate. A gateway key is never accepted on `/admin/*`, and the admin token is never accepted on `/v1/*`. Neither, nor any prompt or output, is logged.

Admin API (all need `Authorization: Bearer $GATEWAY_ADMIN_TOKEN`; errors use the OpenAI envelope, `invalid_admin_token` on 401):

| Endpoint | Result |
| --- | --- |
| `POST /admin/keys` `{"name": "…"}` | 201 with the key and its `secret` (returned only here) |
| `GET /admin/keys` | `{"data": [...]}`, newest first, never the secret or digest |
| `DELETE /admin/keys/{id}` | 200 with the key; revoking twice leaves the row unchanged; unknown ID 404 `key_not_found` |
| `GET /admin/usage?from&to&key_id&model&group_by` | totals, zero-filled daily `series`, `groups` (only for `group_by=model\|key`; at most 50 model groups by requests descending then alias, the rest summed in a separate `other` object, `null` when nothing overflowed), `providers` error rates and the catalog `aliases`; dates are `YYYY-MM-DD` UTC and both ends are inclusive; invalid input is rejected with the error envelope |
| `GET /admin/requests?from&to&key_id&model&status&limit&before` | `{"data": [...], "next_before"}`, newest first; `status` is `success`, `error`, `cancelled`, `rejected` or `in_flight`; `limit` 1 to 100 (default 50); pass `next_before` back as `before` for the next page (`null` on the last) |
| `GET /admin/requests/{id}` | one request, its attempts and the totals over attempts with known usage (`null` if none); unknown ID 404 `request_not_found`; an in-flight row has `outcome: null` |
| `GET /admin/keys/{id}/holds` | lists unreleased budget holds; released audit rows remain in storage |
| `POST /admin/keys/{id}/holds/release` | explicit hold IDs, acknowledgement and reason; preserves the release audit record |
| `GET /admin/health/deployments` | per-worker circuit-breaker state and cooldown |
| `GET /metrics` | admin-only Prometheus metrics, including cumulative pre-authentication rejection counters |

Costs in responses are exact decimal strings in plain notation, never rounded. Timestamps are ISO 8601 UTC with `Z`.

`make start` serves the built console from `frontend/dist` at `/` on the same origin as the API, so the console needs no Vite or proxy; unknown `/v1/...` and `/admin/...` paths still return the JSON error envelope. `make dev` serves the console through Vite instead. If `frontend/dist` is missing the API runs without the console. Counts and tokens use SQL aggregates; exact monetary sums stream through Python Decimal arithmetic. Model grouping returns at most 50 aliases plus an explicit overflow aggregate.

Frontend notes: no runtime dependencies were added. `src/sse.ts` is a hand-written SSE decoder; `src/api.ts` exports `apiFetch`, `apiError` (reused by the chat client) and `describe` (turns an error into display text); `sendChat` returns `{requestId, text, stopped}`. `src/styles.css` is a visual-only stylesheet.

### Mock launcher (no KodikRouter, no paid calls)

```sh
cd backend && uv run python -m tests.mock_serve   # 127.0.0.1:8000, own DB backend/data/mock.db
```

Stop the API started by `make dev` or `make start` first: both use `127.0.0.1:8000`. Start the console with `cd frontend && npm run dev`, or build it first (`cd frontend && npm run build`) and open `http://127.0.0.1:8000`. On first start it adds a small known set of requests so the Usage screen has data. Test-only: it serves the app over a mocked upstream with canned completions and a slow stream (15 words, 0.3 s apart, then usage). It reads `GATEWAY_ADMIN_TOKEN` and optional `GATEWAY_FAULT` from `.env` or the environment, and uses a placeholder upstream key. It is for checking the console in a browser, not a substitute for the live check.

## Accounting and storage

SQLite at `backend/data/gateway.db` (or `GATEWAY_DB_PATH`), changed only by Alembic migrations, which the seed applies.

- `chat_requests`: one row per `POST /v1/chat/completions` that passed authentication, rejections after authentication included. Requests rejected before successful authentication are counted, not stored (below). The ID is the `X-Request-ID`; it holds key, alias, stream flag, start/finish time, latency, final deployment, HTTP status, `outcome` (`success`, `error`, `cancelled`, `rejected`; `NULL` while in flight), error code and `usage_complete`.
- `deployment_attempts`: one row per deployment tried, numbered within the request. It copies the deployment's provider, upstream model, prices and currency, so later catalog edits never change history, and stores latency, upstream status, outcome, error code, `injected`, input/output tokens and cost.
- `rejection_counters`: cumulative counts of chat requests rejected before successful authentication, one row per fixed server-defined code (`invalid_api_key`, `too_many_failed_attempts`, `invalid_request_error`, `other`), so at most 4 rows. "Before successful authentication" means `require_gateway_key` never found a non-revoked key: a missing, wrong or revoked key, the throttle's 429, and malformed JSON with a valid key (FastAPI parses the body before it resolves the key, so that 400 is counted, not stored). Valid JSON that fails the schema, an unknown model, a rate-limit or budget 429 and `max_tokens_required` happen after authentication and still store a row. Counts are since the migration and are not date-filtered; the Usage screen and `/admin/usage` do not show them. Admin-only `GET /metrics` exposes them as `gateway_rejected_before_auth_total{error_code="..."}`, one line per code with a count above zero.

Money is exact: prices and costs are `Decimal` values stored as TEXT. One pure function computes `cost = (input_tokens × input_price + output_tokens × output_price) / 1,000,000`, with no rounding. Request totals are not stored; they are the sum of the request's attempts.

Usage completeness: missing usage stays unknown (`NULL` tokens and cost), never zero. A request is usage-complete only when every attempt has known usage, so a real failed attempt without reported usage marks the request incomplete even if the fallback succeeded. Injected faults count as known zero usage. Rejected requests (400, unknown model, rate limit, budget) have no attempts and are complete. A stream cancelled by the client after its first chunk is finalized once as `cancelled`, keeping only usage already reported. Cancellation and unexpected-exception paths finalize rows in local tests. Process termination or a database write failure can still leave unfinished rows.

**Catalog verification flag.** `backend/catalog.json` retains `"verified": false` conservatively: both model IDs completed real requests on 2026-12-14, but catalog prices are estimates and final provider billing has not been reconciled. The startup warning does not mean that live calls have never succeeded.

**Shipped deployments.** On 2026-12-12 a read-only KodikRouter model list showed no field that states Free status; the evidence is the `:free` ID suffix and a catalog price of exactly `0`. `smart-chat` therefore ships two deployments, `smart-chat-primary` (`liquid/lfm-3-1.7b:free`) and `smart-chat-fallback` (`recursive/flint-v1.1:free`), both priced `"0"`. They are Free-labelled models with estimated zero catalog prices, not guaranteed zero billing: the list marks every price `prices_are_estimates: true`, and these models report `provider_reported_with_catalog_fallback`, so final provider billing can differ from the estimate. This gateway computes its own ledger cost from reported token counts and the deployment’s catalog price snapshot; it does not reconcile a provider invoice. Neither guarantees that nothing is billed. `make price-sync` reads this format (flat `input_price_per_1m` and `output_price_per_1m` as JSON numbers, `price_currency`, `pricing_basis: tokens`) and prints the estimate and billing-policy caveat on every changed price. Tests that exercise routing, cost and budgets run on a separate fixed catalog in `backend/tests/fixtures/catalog.json`.

**Live verification (2026-12-14).** With an employer-provided test key, real non-streaming, SSE streaming with final usage and `[DONE]`, the official OpenAI SDK, injected-primary-503 fallback, and client disconnect all passed through the gateway. The cancelled stream closed upstream and retained unknown reported usage separately from its estimate. See [the report](docs/live-demo.md) for request counts, observed usage and limits. The earlier 429 responses used a different account and do not describe the test-key result.

The examples use `max_tokens: 512`: the initial 32-token probes exhausted their output allowance without visible content. The later responses included internal reasoning as well as final text, so a very small output cap can end before an answer appears. This is a token cap, not a money limit. Automated tests continue to mock provider traffic.

## Extras

| Extra | Status |
| --- | --- |
| Mid-stream failure handling | implemented |
| Cancellation (client Stop) | implemented |
| Request-ID access log | implemented |
| CI (lint, types, tests, frontend build) | implemented |
| Price sync | implemented (the catalog source cannot sync the shipped catalog; see `docs/price-sync-endpoint.md`) |
| Circuit breaker | implemented |
| Per-key rate limits and budgets | implemented |
| Routing strategies | implemented |
| Caching | implemented |
| Token estimation | implemented (a heuristic with a measured error, not a bound) |
| Tool calling | implemented |
| Second provider | implemented |
| Prometheus metrics and load testing | implemented |

Each implemented extra has backend tests under `backend/tests` that mock provider traffic at the HTTP transport. The separate live probe also checked cancellation and gateway fallback between the two KodikRouter deployments; it did not live-test every extra. `docs/m5-fixes.md` records evidence for four of them (token estimation, circuit breaker and health, price sync, cancellation). The others (routing strategies, caching, tool calling, metrics and load testing) are covered only by those tests. The second provider has mocked integration coverage (`test_provider_openai_compat.py`: requests through the gateway reach a mocked OpenAI-compatible endpoint, streaming included, and the attempt records that provider); that second-provider path has not been live-tested.

### Local load-test result

`make loadtest N=200 C=10` creates its own temporary database and mocked upstream; it uses no provider key. On 2026-12-13 on the development macOS machine, 200 non-streaming requests at concurrency 10 produced 0 errors, 199.3 requests/s, p50 30.8 ms, p95 112.4 ms and p99 372.6 ms. All 200 requests were finalized in the ledger. This is one local measurement, not a throughput guarantee or real-provider benchmark.

## Known limitations

- The five bounded KodikRouter live scenarios passed with the employer test key on 2026-12-14. This is not a load or reliability guarantee. Final provider billing and live cross-provider fallback remain unverified; the catalog flag remains false. Estimated zero prices are not proof of zero final charges.
- Process termination or a database write failure can leave unfinished rows; automatic recovery and retention are not implemented.
- Validation errors use a generic placeholder for unknown field names; rejected input is not echoed.
- Usage response bytes depend on alias length; there is no separate response-byte cap. Counts and tokens use SQL; costs use streamed Decimal sums. Group-by-key size grows with admin-created keys.
- Rejections before authentication are counted, not stored one row each. This departs from the archived brief (`docs/archive/product-brief.md`), which asks for a row per chat call including rejections, because most listed fields do not exist for them. The per-request access log still records each one individually.
- Only the number of counter rows is bounded (at most 4). Rejections still cost one SQLite write each, WAL and access-log growth are unchanged, and authenticated rejections and attempts still grow without a bound or pruning.
- Request bodies are limited to 8 MiB in total, enforced inside the app; a reverse proxy in front should still set its own limit, and connection or header limits are uvicorn's defaults.
- Docker was checked only on macOS.

## Repeatable offline checks

The evidence is automated and mocked: the SDK test (`backend/tests/test_sdk.py`), routing, streaming and ledger tests, and the mock launcher (`tests.mock_serve`, which honors `GATEWAY_FAULT`), which shows an injected 503, the fallback, two attempts and the priced request in the console. It is a canned upstream, not KodikRouter.

## Verification and submission status

Local checks: `make check` runs lint, type checks, backend/frontend tests and the production build. `node scripts/checks/docs-check.mjs --strict` checks documentation. Provider traffic in automated tests is mocked; the official OpenAI SDK is tested against a real loopback gateway.

The built console has also been exercised locally with an isolated database and mocked upstream: key creation/copy/revocation, streamed and non-streamed chat, injected fallback, cancellation, accounting, and key/model/status filters. These checks do not establish real-provider availability or billing.

The historical `m5-complete-r2` audit remains **Partial**, with attested independence, 49 of 532 items independently credited, 152 inspected units, 27 Low findings and no open Critical/High/Medium findings at its final render. Its round cap and remaining coverage are disclosed; no historical ledger is reset or declared complete. Earlier plans and reviews describe their own snapshots, not the current tree.

The five bounded live scenarios passed on code commit `cf47786`; see [the live report](docs/live-demo.md). CI must be successful on the exact final pushed commit before claiming submission readiness. The older [clean-clone rehearsal](docs/rehearsal-report.md) covers its named commit only.

## Key decisions and tradeoffs

- SQLite and one FastAPI process keep setup small; WAL permits reads alongside writes. Retention, multi-worker rate limits and distributed breaker state are outside this implementation.
- Decimal strings preserve money exactly. Unknown provider usage stays unknown; heuristic estimates are stored and shown separately.
- Fallback belongs to the gateway and stops once output starts. This avoids switching models inside a response.
- Pre-authentication rejections use four cumulative counters plus sanitized access logs, instead of unbounded per-request database rows. Authenticated accounting remains detailed.

## Next steps

1. Reconcile final provider billing before changing the conservative catalog verification flag; live-test cross-provider fallback only with authorized credentials and a request budget.
2. Confirm CI for the exact final pushed commit and repeat setup from a clean checkout.
3. Add retention and recovery for interrupted/database-failed requests, shared limits for multiple workers, and catalog pagination for the public price-sync source.

## AI use

Claude Code (Anthropic) generated the initial project scaffolding: this README skeleton, CI and Git hook configuration, check scripts and agent instructions. The repository owner reviews and authorizes changes and commits. Claude Code assisted with application code, tests and follow-up fixes. OpenAI Codex compared the assignment with the implementation, exercised the console locally, and assisted with submission corrections. Automated checks and human decisions supplement these tools; AI-generated reviews are not proof of full coverage. Automated tests mock provider traffic. A separate bounded live check on 2026-12-14 exercised the five scenarios documented in `docs/live-demo.md`.
