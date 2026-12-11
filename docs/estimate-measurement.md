# Token estimate: measured error

`estimate_prompt_tokens` (`backend/app/usage/estimate.py`) is a heuristic: `ceil(chars / 4)` per
message plus 4 framing tokens. This page records how it compared with a real tokenizer on one
small synthetic corpus.

## Limits of this evidence

- The reference is tiktoken's `o200k_base`, an OpenAI tokenizer. It is a reference tokenizer,
  not proof of what KodikRouter's models count. Their tokenizers may differ.
- The errors below hold for this 12-item corpus only. They are not a bound for arbitrary input.
- Only message content was compared; the 4-token per-message overhead is an unmeasured assumption.
- The corpus is synthetic text written for this check; no project data and no provider calls.

## Setup

- tiktoken 0.14.0 (with regex 2026.12.10, requests 2.34.2, certifi 2026.11.20,
  charset-normalizer 3.5.3, idna 3.22, urllib3 2.8.0), installed from PyPI into a throwaway
  venv. `pyproject.toml` and `uv.lock` are unchanged.
- One download: the `o200k_base` encoding file, on first use.

Reproduce from the repo root (`SCRATCH` is any scratch directory outside the tracked tree):

```sh
uv venv "$SCRATCH/tok"
uv pip install --python "$SCRATCH/tok/bin/python" tiktoken==0.14.0
TIKTOKEN_CACHE_DIR="$SCRATCH/cache" PYTHONPATH=backend "$SCRATCH/tok/bin/python" \
  scripts/measure_estimate.py
```

## Result

| item | chars | reference | estimate | error | error % |
| --- | ---: | ---: | ---: | ---: | ---: |
| english-short | 25 | 7 | 7 | +0 | +0.0 |
| english-medium | 145 | 30 | 37 | +7 | +23.3 |
| english-long | 1544 | 289 | 386 | +97 | +33.6 |
| georgian-short | 26 | 8 | 7 | -1 | -12.5 |
| georgian-medium | 106 | 31 | 27 | -4 | -12.9 |
| georgian-long | 640 | 221 | 160 | -61 | -27.6 |
| code-python | 211 | 53 | 53 | +0 | +0.0 |
| code-json | 89 | 28 | 23 | -5 | -17.9 |
| punctuation | 84 | 32 | 21 | -11 | -34.4 |
| digits | 76 | 36 | 19 | -17 | -47.2 |
| mixed | 79 | 33 | 20 | -13 | -39.4 |
| one-char | 1 | 1 | 1 | +0 | +0.0 |

Maximum observed absolute error on this corpus: **47.2%** (digits). The heuristic overestimates
longer English (up to +33.6%) and underestimates Georgian, punctuation, digits and mixed text
(down to -47.2%). It is a coarse budgeting guard, not an accurate count, and the error does not
shrink with length: it was +33.6% for the longest English item.
