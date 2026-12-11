# Live demo report

Result: **no live check was run.** Step 22 is recorded `accepted`, not `done`, and `backend/catalog.json` keeps `"verified": false`.

No live completion request was made, no paid call was made, and no billing setting was changed. The owner's spending limit is $0.

## Why it was not run

The available evidence does not establish guaranteed zero billing for the selected models, `liquid/lfm-3-1.7b:free` and `recursive/flint-v1.1:free`. This does not mean they charge money; it means zero charge was not proven.

- The zero prices in the catalog came from KodikRouter's authenticated model-list response, which flagged them as estimates. An estimate does not prove zero final billing, and neither does the `:free` suffix.
- The official pages read (`/docs`, `/models`, `/pricing`, `/docs/ratelimits`, `/docs/errors`, `/docs/routing`, `/docs/auth` on `kodikrouter.ru`) do not describe a Free label or free-model billing, and the two model IDs were not listed there.
- `/docs/errors` says a zero balance blocks paid models and is allowed for free ones. That is account state, not a guarantee for these models, and the docs say a positive balance can go negative.
- A per-key credit limit and a model allowlist are mentioned, but without amounts or behaviour at the limit. A zero balance is not treated as a proven zero-charge guarantee.
- Upstream fallback is the aggregator's own policy and `allow_fallbacks` defaults to true. How extra attempts are billed is not stated. The documented SDK retries could also add attempts.
- The payment-card issue was not verified.

## Untested scenarios (unchanged, still to run)

Each needs a proven zero-charge control first, then the model-list refresh just before the first call. Every request must bypass the cache, disable SDK retries and set `allow_fallbacks` false, so one request is one upstream attempt.

1. Non-streaming `smart-chat` call reaching `smart-chat-primary`, with recorded cost `"0"`.
2. Streaming call, with usage reported in the final chunk.
3. Call through the OpenAI SDK with `max_retries=0`.
4. Forced fallback (`GATEWAY_FAULT` on the primary) landing on `smart-chat-fallback`. The gateway's second deployment is the only expected extra attempt.
5. Client disconnect partway through a stream.

Also unverified: live usage reporting, live model IDs and prices, and that each shipped deployment completes at a recorded cost of `"0"`. Until all of that is done, `verified` stays `false` and step 23 does not apply.
