# Price-sync endpoint evidence

Gate G-NET-3. Two unauthenticated `GET https://api.kodikrouter.ru/v1/catalog/models` requests were made on 2026-12-12, with no key, no retries and no redirect following. The first returned HTTP 200 but its body was discarded by mistake; the owner approved exactly one replacement, which captured the body. No third request was made.

| | Status | Content type | Size |
| --- | --- | --- | --- |
| Request 1 | 200 | `application/json` | 156295 bytes |
| Request 2 | 200 | `application/json` | 156295 bytes |

## Field names seen (names only, no prices)

Top level: `items`, `total`, `facets`. `total` is 845 but `items` held 100 rows, so one response is a page, not the whole list; no pagination parameter was observed and none was probed.

Row fields: `id`, `name`, `provider`, `input_price_per_1m`, `output_price_per_1m`, `cache_read_price_per_1m`, `cache_write_price_per_1m`, `price_currency`, `pricing_basis`, `prices_are_estimates`, `billing_policy`, `context_length`, `max_completion_tokens`, `api_surface`, `api_surfaces`, `categories`, `use_case_categories`, `input_modalities`, `output_modalities`, `supported_parameters`, `supported_voices`, `audio_pricing`, `media_pricing`, `media_pricing_endpoints`, `media_capabilities`, `description`, `knowledge_cutoff`, `release_date`, `series`, `distillable`, `zero_data_retention`.

## Outcome: conclusive

The body lists models with `input_price_per_1m` and `output_price_per_1m` as JSON numbers, plus `price_currency`, `pricing_basis` and `prices_are_estimates`. `pricing_basis` is `tokens` on 86 rows and `provider_reported` on 14; the existing refusal rules apply unchanged, so a `provider_reported` row refuses.

`cd backend && uv run python -m app.pricing.sync --catalog` (add `--apply` to write) reads this source. The `make price-sync` target does not pass `--catalog`: it only forwards `--apply` through `APPLY=1`, so it always uses `/v1/models`. With `--catalog` no key is sent, rows come from `items`, and the same `Decimal`, currency, unit and refusal rules apply. `/v1/models` stays the default and is unchanged.

## Limits

- The observed page cannot sync the shipped catalog: it listed the fallback model but not the primary, so `--catalog` refuses with "upstream model not listed" and writes nothing. This change adds no pagination support; whether the endpoint can page by a parameter is unknown and was not probed.
- The captured body was not committed; it stayed in the ledger scratch directory.
