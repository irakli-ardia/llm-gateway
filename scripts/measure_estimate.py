"""Measure backend/app/usage/estimate.py against the tiktoken o200k_base reference tokenizer.

Synthetic corpus only. Not part of the test suite: tiktoken is not a project dependency and
the encoding is downloaded once on first use. Reproduce (from the repo root):

    uv venv "$SCRATCH/tok" && uv pip install --python "$SCRATCH/tok/bin/python" tiktoken==0.14.0
    TIKTOKEN_CACHE_DIR="$SCRATCH/cache" PYTHONPATH=backend "$SCRATCH/tok/bin/python" \
        scripts/measure_estimate.py
"""

import sys

import tiktoken

from app.usage.estimate import MESSAGE_OVERHEAD, estimate_prompt_tokens

ENCODING = "o200k_base"

CORPUS: dict[str, str] = {
    "english-short": "Hello, how are you today?",
    "english-medium": (
        "The quick brown fox jumps over the lazy dog. Routing falls back to the next "
        "deployment only on timeouts and a small set of upstream status codes."
    ),
    "english-long": (
        "A gateway sits between clients and model providers. It authenticates each request, "
        "picks a deployment from an ordered catalog, records every attempt with its exact "
        "cost, and returns the first successful completion. When an upstream call times out "
        "or answers with a rate limit, the router moves on to the next deployment, because "
        "a retry inside the same provider would only add latency. " * 4
    ),
    "georgian-short": "გამარჯობა, როგორ ხარ დღეს?",
    "georgian-medium": (
        "საქართველო მდებარეობს ევროპისა და აზიის გზაჯვარედინზე. თბილისი მისი დედაქალაქია "
        "და ქვეყნის უდიდესი ქალაქი."
    ),
    "georgian-long": (
        "ქართული ენა ერთ-ერთი უძველესი ცოცხალი ენაა და მას საკუთარი ანბანი აქვს. "
        "ქართული დამწერლობა შედგება ოცდაცამეტი ასოსგან, რომლებიც თითოეული ერთ ბგერას გადმოსცემს. "
    )
    * 4,
    "code-python": (
        "def cost(input_tokens, output_tokens, in_price, out_price):\n"
        "    if input_tokens is None or output_tokens is None:\n"
        "        return None\n"
        "    return (input_tokens * in_price + output_tokens * out_price) / 1_000_000\n"
    ),
    "code-json": (
        '{"model": "smart-chat", "messages": [{"role": "user", "content": "hi"}], "stream": false}'
    ),
    "punctuation": (
        "!!! ??? ... --- ((())) [[[]]] {{{}}} @@@ ### $$$ %%% ^^^ &&& *** ~~~ ;;; ::: ,,, |||"
    ),
    "digits": "3.14159265358979 2718281828459045 1234567890 0.000000123 1e-7 99999999999999",
    "mixed": "Tbilisi (თბილისი) has 1,100,000 people; see https://example.com/a?b=1&c=2 — ok?",
    "one-char": "a",
}


def main() -> int:
    enc = tiktoken.get_encoding(ENCODING)
    print(f"tiktoken {tiktoken.__version__}, encoding {ENCODING}, items {len(CORPUS)}")
    print("| item | chars | reference | estimate | error | error % |")
    print("| --- | ---: | ---: | ---: | ---: | ---: |")
    worst = 0.0
    for name, text in CORPUS.items():
        ref = len(enc.encode(text))
        est = estimate_prompt_tokens([text]) - MESSAGE_OVERHEAD  # content only
        err = est - ref
        pct = 100 * err / ref
        worst = max(worst, abs(pct))
        print(f"| {name} | {len(text)} | {ref} | {est} | {err:+d} | {pct:+.1f} |")
    print(f"max absolute error: {worst:.1f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
