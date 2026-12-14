# Live demo report

## Current result: 2026-12-14

Five bounded live scenarios passed through the real gateway on code commit `cf47786`, using the employer-provided test key from `.env`. The assignment offers a key on request; the earlier attempt used the owner's different account. No production code, catalog, existing database or historical audit ledger was changed for this check.

The probe ran the real app, router and KodikRouter adapter on loopback with a temporary migrated SQLite database and temporary gateway/admin credentials. It used real upstream HTTP, not mocked provider responses. A transport guard allowed at most one real upstream completion per scenario, with no HTTP or SDK retries or redirects; it added `provider.allow_fallbacks: false` to prevent aggregator fallback. Temperature 0.2 bypassed caching. Authenticated model metadata was refreshed before each batch; both shipped IDs were listed with zero estimated token prices.

### Requests and results

The owner approved two batches: five requests capped at 32 output tokens, then five capped at 512. There were ten upstream completion requests in total, plus read-only model-list checks. The first batch returned 200 and usage, but no visible answer, so it did not establish a successful demo or cancellation. In the second batch, responses included internal reasoning and final content; all five scenarios below passed. Prompts, generated text, reasoning text and credentials are not stored in this report.

| Scenario | Observed result | Reported input/output tokens | Ledger result |
| --- | --- | --- | --- |
| Non-streaming | 200, non-empty answer, public alias, primary deployment | 16 / 45 | success, complete usage, cost `"0"` |
| SSE streaming | 200, visible content, final usage and `[DONE]` | 16 / 39 | success, complete usage, cost `"0"` |
| Official OpenAI SDK | 200, parsed non-empty answer and usage, primary header | 16 / 45 | success, complete usage, cost `"0"` |
| Forced fallback | injected primary 503, real fallback 200, correct deployment header | 8 / 43 on fallback | two attempts, first injected with zero usage, then success and cost `"0"` |
| Client disconnect | client closed after first visible content, before `[DONE]`; upstream closed | not reported before disconnect | cancelled, incomplete reported usage, null reported tokens/cost, separate output estimate |

Completed-response usage matched the persisted attempt tokens. Every upstream response was closed. The disconnect had no observed upstream `[DONE]` and finalized as cancelled; no missing provider usage was invented. The SDK used `max_retries=0`.

### Limits

- This verifies these five bounded scenarios, not all extras, every provider, or sustained production reliability. The browser checks remain the earlier isolated mock-upstream checks.
- Both actual deployments used KodikRouter. Cross-provider fallback still has mocked integration coverage only.
- Ledger cost `"0"` is calculated from reported tokens and the catalog price snapshot. It is not a provider invoice or proof of zero final billing. No account balance or billing setting was changed.
- `backend/catalog.json` retains `"verified": false` because final billing is not reconciled. Historical plans and audits retain their original verdicts.

## Historical step 22

Historical step-22 result: **no live check was run at that time.** Step 22 is recorded `accepted`, not `done`, and `backend/catalog.json` keeps `"verified": false`.

At step 22, no live completion request was made and no billing setting was changed. The owner's spending limit is $0.

### Why it was not run at step 22

The available evidence does not establish guaranteed zero billing for the selected models, `liquid/lfm-3-1.7b:free` and `recursive/flint-v1.1:free`. This does not mean they charge money; it means zero charge was not proven.

- The zero prices in the catalog came from KodikRouter's authenticated model-list response, which flagged them as estimates. An estimate does not prove zero final billing, and neither does the `:free` suffix.
- The official pages read (`/docs`, `/models`, `/pricing`, `/docs/ratelimits`, `/docs/errors`, `/docs/routing`, `/docs/auth` on `kodikrouter.ru`) do not describe a Free label or free-model billing, and the two model IDs were not listed there.
- `/docs/errors` says a zero balance blocks paid models and is allowed for free ones. That is account state, not a guarantee for these models, and the docs say a positive balance can go negative.
- A per-key credit limit and a model allowlist are mentioned, but without amounts or behaviour at the limit. A zero balance is not treated as a proven zero-charge guarantee.
- Upstream fallback is the aggregator's own policy and `allow_fallbacks` defaults to true. How extra attempts are billed is not stated. The documented SDK retries could also add attempts.
- The payment-card issue was not verified.

### Scenarios untested at step 22 (superseded by the current result above)

The historical execution plan required a proven zero-charge control first, then the model-list refresh just before the first call. Every request must bypass the cache, disable SDK retries and set `allow_fallbacks` false, so one request is one upstream attempt.

1. Non-streaming `smart-chat` call reaching `smart-chat-primary`, with recorded cost `"0"`.
2. Streaming call, with usage reported in the final chunk.
3. Call through the OpenAI SDK with `max_retries=0`.
4. Forced fallback (`GATEWAY_FAULT` on the primary) landing on `smart-chat-fallback`. The gateway's second deployment is the only expected extra attempt.
5. Client disconnect partway through a stream.

At that time, live usage reporting and successful completions were unverified. The current result above supersedes that availability limitation; final billing remains unverified. The historical step-22/23 ledger state is not changed by this later check.


## 2026-12-13 bounded live probe

The owner authorized live verification and reported an unfunded account. Official provider documentation allows free models at zero balance and blocks paid models at non-positive balance. Two authenticated model-list reads returned 200 and listed both shipped model IDs with zero token prices, `prices_are_estimates: true` and `provider_reported_with_catalog_fallback`. Those fields do not establish final billing.

Two real upstream completion requests were then attempted, one per shipped model, with a neutral prompt, `max_tokens: 8`, temperature 0.2 (cache bypass), no HTTP retries or redirects, and `provider.allow_fallbacks: false`. The application used a temporary migrated database and temporary gateway credentials; the existing `.env` provider key was read only by the probe and never printed. No billing settings were changed.

- Primary: upstream returned 429. The gateway tried its normal eligible fallback, but the probe's one-upstream-request safety guard refused that second attempt and raised an exception, yielding gateway 500. This 500 is a probe limitation, not evidence that production fallback is broken.
- Fallback: the primary was locally fault-injected with 503; the one real fallback request returned 429 `rate_limited`, propagated as gateway 429. The provider error referred to balance/limits; its full text was not retained in this report.

No successful real completion, token usage or final billed cost was established. Streaming, SDK, successful real fallback and disconnect checks remain blocked and were not attempted after the two refusals. `verified` remains false. Next: ask the provider/employer for enabled free quota or a working funded test key with an agreed enforceable spending control. Do not infer zero final billing from the local ledger's zero-price catalog.

Sources: [errors and balance rules](https://kodikrouter.ru/docs/errors), [routing controls](https://kodikrouter.ru/docs/routing).
