from decimal import Context, Decimal, Inexact, localcontext

# Default precision is 28 digits; this one is wide enough that rounding raises instead of happening.
EXACT = Context(prec=200, traps=[Inexact])


def cost(
    input_tokens: int | None,
    output_tokens: int | None,
    input_price_per_1m: Decimal,
    output_price_per_1m: Decimal,
) -> Decimal | None:
    """Exact cost, no rounding; unknown usage stays unknown instead of becoming zero."""
    if input_tokens is None or output_tokens is None:
        return None
    with localcontext(EXACT):
        return (input_tokens * input_price_per_1m + output_tokens * output_price_per_1m) / 1_000_000
