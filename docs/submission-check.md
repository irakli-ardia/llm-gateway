# Submission verification

Date: 2026-12-13. Base commit before submission corrections: `1a25f19dfa6f5f0eb069066c21971f47a1fd46e3`.

## Scope

Fix counter-only rejection details in the Playground; distinguish null/string group keys; correct singular overflow labels; validate overflow series; update README, caveats and historical audit summary. No historical execution or audit ledger was changed.

## Evidence

- UI regression: three tests failed before the rejection-detail fix and passed after it (401 invalid key, auth-throttle 429, oversized-body 413).
- Final code checks passed: `make check` (405 backend tests, 84 frontend tests, lint, typecheck and production build). Documentation-only follow-ups passed `node scripts/checks/docs-check.mjs --strict` and `git diff --check`.
- A read-only reviewer inspected the final UI/doc corrections and found no blocking issue; hold-list wording, metadata wording and the throttle docstring formatting were corrected from its feedback.
- Base commit CI was successful: [run 85](https://github.com/irakli-ardia/llm-gateway/actions/runs/49079639926). This does not certify the new commit.
- On 2026-12-14, an employer test key passed non-streaming, streaming with usage, the official SDK, injected fallback and client disconnect on code commit `cf47786`. The earlier owner-account 429 results are historical. See [live report](live-demo.md) for the ten-request budget, results and limits. Final provider billing remains unverified.

## Submission conditions

The final commit must be pushed and its exact-head CI must succeed before claiming CI verification. Repeat setup from a clean checkout when dependencies are available. Current local tests/build do not replace that rehearsal. No blanket claim of full verification is made, and the catalog remains unverified.

## Live follow-up

The 2026-12-14 follow-up changes documentation and raises the example output cap to 512. It changes no production code or catalog. It does not retroactively certify a historical audit or the CI of a future documentation commit.
