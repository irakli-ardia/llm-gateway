"""Token estimates for budgeting and for attempts whose provider reported no usage.

Estimates live only in the estimated_* columns: reported usage stays null when none was sent.
"""

from collections.abc import Sequence
from math import ceil

CHARS_PER_TOKEN = 4  # common rule of thumb for English text
MESSAGE_OVERHEAD = 4  # role and framing tokens per message
# Heuristic only: accuracy varies by model, language and content. On a 12-item synthetic corpus
# against tiktoken o200k_base (a reference tokenizer, not KodikRouter's) it ran up to 47% under
# and 34% over (see docs/estimate-measurement.md). Those figures are corpus-specific,
# not a bound for arbitrary input. Use it for rough budgeting guards, never for billing.


def estimate_prompt_tokens(contents: Sequence[str]) -> int:
    return sum(ceil(len(text) / CHARS_PER_TOKEN) + MESSAGE_OVERHEAD for text in contents)


def estimate_output_tokens(chars: int) -> int:
    return ceil(chars / CHARS_PER_TOKEN)
