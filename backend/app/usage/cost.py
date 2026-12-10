from decimal import Decimal


def cost(
    input_tokens: int | None,
    output_tokens: int | None,
    input_price_per_1m: Decimal,
    output_price_per_1m: Decimal,
) -> Decimal | None:
    """Exact cost, no rounding; unknown usage stays unknown instead of becoming zero."""
    if input_tokens is None or output_tokens is None:
        return None
    return (input_tokens * input_price_per_1m + output_tokens * output_price_per_1m) / 1_000_000
