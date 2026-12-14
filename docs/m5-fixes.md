# M5 fixes

Record of the fixes made after the `m5-complete` audit (verdict `Partial`: 3 Medium, 20 Low, independence unproven). At the original audit, live verification was unavailable. Five bounded KodikRouter scenarios later passed on 2026-12-14; final billing is still unverified and `backend/catalog.json` keeps `"verified": false`. Tests are cited as `file::test`; backend files are under `backend/tests/`, frontend files under `frontend/tests/`.

## Findings

| Finding | Disposition | Evidence |
| --- | --- | --- |
| f1, f21 | Fixed. An unexpected exception finalizes the row `error` (or `cancelled`) with one `error` attempt, and the primed upstream is closed. | `test_finalize.py::test_unexpected_exception_finalizes_the_row_as_error`, `::test_unexpected_exception_before_the_first_chunk_finalizes_and_closes`, `::test_unexpected_exception_after_the_first_chunk_finalizes_as_error`, `::test_cancelling_mid_upstream_finalizes_cancelled_and_closes` |
| f2 | Fixed by D3: a connection failure is terminal. The breaker still counts it. | `test_routing.py::test_connection_failure_does_not_fall_back`, `::test_connection_failures_still_open_the_breaker` |
| f3 | Implemented under D1; residual risk assessed Low. A valid key or admin token passes from a locked address. | `test_auth.py::test_valid_credentials_pass_from_a_locked_address`, `::test_locked_address_evaluates_wrong_credentials_again_after_the_window`, `::test_sixth_failure_in_a_minute_is_429_with_retry_after` |
| f4 | Fixed. The Usage screen filters the requests table by status. | `usage-screen.test.tsx` "filters the requests table by status without changing the totals", `usage-parts.test.tsx` "sends status to the requests list only" |
| f5 | Open. | See open items. |
| f6 | Implemented features and their caveats are documented in the README. | See "Extras evidence". |
| f7 | Fixed. A 405 keeps `Allow`. | `test_app.py::test_405_keeps_allow_header` |
| f8 | Fixed. An unknown field name is not echoed. | `test_app.py::test_unknown_field_name_is_not_echoed` |
| f9, f23 | The admission-cancellation test characterizes the tested path (it passed before the change); explicit release handles stuck holds. | `test_holds.py::test_cancellation_while_awaiting_admission_leaves_no_hold`, `::test_release_frees_exactly_that_amount_and_keeps_usage_unknown` |
| f10 | Fixed. Explicit SQLite busy timeout. | `test_bounded_reads.py::test_writes_are_not_blocked_by_an_open_read` |
| f11, f12 | Open, not expanded. | See open items. |
| f13 | Fixed. The Keys tab reloads when it becomes visible. | `keys-screen.test.tsx` "reloads when the tab becomes visible and keeps a fresh secret" |
| f14, f15 | Fixed. A key change clears the model list, unmount aborts the chat, the Stream checkbox has a minimum tap size. | `playground-screen.test.tsx` "clears the model list and selection when the key changes", "aborts the chat on unmount", "gives the Stream checkbox a minimum tap size in the stylesheet" |
| f16, f22 | Fixed. Missing usage records an estimate, kept apart from reported usage. | See "Estimated usage". |
| f17 | Fixed. Deployment health API and console. | `test_health.py::test_lists_every_deployment_with_state`, `deployment-health.test.tsx` |
| f18 | Fixed as a second source. `/v1/models` stays the default. | `test_price_sync.py::test_catalog_items_shape_syncs_and_a_partial_page_refuses`, `::test_catalog_flag_sends_no_credentials_and_a_missing_model_writes_nothing`; `docs/price-sync-endpoint.md` |
| f19 | Fixed. The playground sends an optional `max_tokens`, so a capped key succeeds. | `playground-screen.test.tsx` "sends max tokens only when filled, so a capped key succeeds" |
| f20 | Partly fixed. Model groups and the cells held are capped; response bytes are not capped and disk growth is open (see "Bounded reads"). | `test_bounded_reads.py` (group cap, `other` overflow, cell counts at two sizes), `::test_a_range_over_the_cap_is_rejected` |

## New behaviour

- **Estimated usage** is stored in separate nullable columns (`estimated_input_tokens`, `estimated_output_tokens`, `estimated_cost`, migration 0004) and exposed as separate keys. It is never summed into `cost`, `input_tokens`, `output_tokens` or `usage_complete`, and is never written when the provider reported usage. It covers a success without usage, a stream without a usage chunk and a stream cancelled after visible text. The heuristic has a documented error and is not a bound. Tests: `test_estimate.py`, `test_estimated_usage.py::test_success_without_usage_stores_an_estimate`, `::test_stream_without_a_usage_chunk_stores_an_estimate`, `::test_cancelled_stream_after_visible_text_stores_an_estimate`, `::test_reported_usage_gets_no_estimate`, `::test_estimating_does_not_log_prompt_or_output`, `test_estimated_api.py::test_mixed_window_never_blends_reported_and_estimated`, `usage-parts.test.tsx` "marks estimated usage as text and keeps it out of the reported cells". Migration parity: `test_ledger.py::test_migration_matches_models`.
- **Deployment health** (`GET /admin/health/deployments`, admin token only) reports breaker state per worker, in memory; it resets on restart and differs between workers. Reading it does not change breaker state: `test_health.py::test_status_is_read_only_around_the_cooldown`, `::test_requires_the_admin_token`.
- **Explicit hold release** (`GET /admin/keys/{id}/holds`, `POST /admin/keys/{id}/holds/release`, migration 0005): admin token, explicit hold ids, acknowledge flag and reason; audited; frees exactly that amount once; the attempt cost stays null, so usage still reports unknown. Nothing releases a hold by age. Tests: `test_holds.py::test_release_needs_the_admin_token_and_an_explicit_request`, `::test_release_refuses_another_keys_hold_unknown_ids_and_repeats`, `::test_two_concurrent_releases_free_the_hold_once`, `::test_settling_after_a_release_cannot_free_it_twice`, `::test_nothing_releases_a_hold_by_age`, `::test_migration_adds_and_removes_the_hold_columns`.
- **Throttle semantics (D1).** Invalid credentials are throttled per address (429 with `Retry-After` on the sixth failure in the window); valid credentials are neither refused nor counted. Accepted residual risk, assessed Low under D1: a locked address can keep guessing and a correct guess succeeds, so gateway keys and the admin token must stay high-entropy. `X-Forwarded-For` is ignored (`test_auth.py::test_forwarded_for_is_ignored`).
- **Fallback list (D3).** Fallback happens only on timeout, 429, 502, 503 and 504, matching `AGENTS.md`. A connection failure that is none of these returns the 502 `upstream_unavailable` envelope without contacting a second deployment, for streaming and non-streaming. `test_routing.py::test_eligible_failure_falls_back` and `::test_ineligible_failure_does_not_fall_back` cover the list.
- **Bounded reads (D2).** Rows rejected after authentication are still stored; nothing is deleted or sampled (rejections before authentication: see "Rejection counters"). Counts and tokens come from SQL; costs are summed with `Decimal` over streamed rows with no SQL `SUM` or `CAST` on a money column (`test_bounded_reads.py::test_cost_sum_is_exact_and_no_sql_sum_touches_money`). A date range over the cap (366 days) is a 400, and request lists are limited.
  - **Capped:** `group_by=model` returns at most 50 groups (request count descending, alias ascending) plus a separate top-level `other` (`group_count`, `totals`, `series`), or `null` when nothing overflowed. The cell dictionaries contain at most 52 × D cells (50 groups + overall + overflow, D at most 366 day buckets). Concurrent cost maps also occupy memory of the same order; 52 × D is not a bound on total peak allocations. Both remain independent of distinct alias count. Aliases are never truncated or merged.
  - **Not capped:** response bytes. The 50 returned aliases are client-supplied strings without a separate alias-length cap (new request bodies are limited to 8 MiB), so response size grows with alias length.
  - **Open:** disk growth. `group_by=key` is unchanged; it is bounded by the number of admin-created keys.

## Rejection counters

Amends D2 for chat requests rejected before successful authentication only; existing rows stay. Each such request increments a cumulative counter (table `rejection_counters`, migration 0006, `error_code` primary key, `count`, `last_at`) in one atomic upsert instead of writing a `chat_requests` row. The key set is fixed and server-defined (`invalid_api_key`, `too_many_failed_attempts`, `invalid_request_error`, `other`); any other value is stored as `other`, so the table never exceeds 4 rows.

- **Classification:** "rejected before successful authentication", not "invalid credentials". `request.state.authenticated` is set in exactly one place, `require_gateway_key`, once the lookup finds a non-revoked key. An unset flag means authentication was not established. Malformed JSON with a valid key is counted as `invalid_request_error`, because FastAPI parses the body before it resolves dependencies. Valid JSON that fails the schema, an unknown model, a rate-limit 429, a budget 429 and `max_tokens_required` are authenticated rejections and keep their row.
- **Cumulative:** counts are since the migration and are not date-filtered. The Usage screen and `/admin/usage` are unchanged.
- **Departure from the archived brief:** `docs/archive/product-brief.md` asks for one row per chat call including rejections with the fields available. Most listed fields do not exist for an unauthenticated request, and the sanitized per-request access log still records each one individually.
- **Metrics:** admin-only `GET /metrics` renders `gateway_rejected_before_auth_total{error_code="..."}`, one line per code with a count above zero.
- **Remaining exposure:** only the counter-row cardinality is bounded. Every rejection is still one SQLite write, WAL and access-log growth are unchanged, and authenticated rejections and attempts still grow without a bound or pruning.
- **Tests:** `test_rejection_counters.py`, `test_ledger.py`, `test_metrics.py`; `test_request_detail.py::test_rejected_call_has_no_attempts` and the 401 expectations in `test_routing.py` follow the counter policy.

## Extras evidence

Supporting evidence for four extras; the README identifies the remaining mocked integration coverage.

| Extra | Evidence |
| --- | --- |
| Token estimation | Estimated usage above. |
| Circuit breaker and health | `test_routing.py::test_connection_failures_still_open_the_breaker`, `test_health.py`, `deployment-health.test.tsx`. |
| Price sync | `test_price_sync.py`; the catalog source cannot sync the shipped catalog because the observed page does not list the primary model (`docs/price-sync-endpoint.md`). |
| Cancellation | `test_streaming.py::test_disconnect_mid_stream_closes_upstream_and_finalizes_cancelled`, `test_estimated_usage.py::test_cancelled_stream_after_visible_text_stores_an_estimate`. |

## Open items

- **Disk growth (f20).** Every authenticated rejection and every attempt is still stored; unauthenticated rejections are counted instead, which bounds only the counter rows, not write load or disk.
- **f5.** No CI job builds the Docker image and two base images are unpinned. Fixing it needs installs and network access.
- **f11.** Several files exceed the size aim in `AGENTS.md`; not split.
- **f12.** `backend/tests/test_breaker.py` keeps its blanket `F401`/`F811` suppression.
- **Final billing and broader live coverage.** Five bounded KodikRouter scenarios passed with the employer test key on 2026-12-14. Final billing and live cross-provider fallback remain unverified. The owner-account 429 attempts on 2026-12-13 are historical. See `docs/live-demo.md`.
- **Successor audit.** `m5-complete-r2` ended Partial with attested independence and incomplete independent coverage; historical results are not rewritten.
