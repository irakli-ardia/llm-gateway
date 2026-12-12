from app.usage.estimate import estimate_output_tokens, estimate_prompt_tokens


def test_estimate_arithmetic() -> None:
    assert estimate_prompt_tokens([]) == 0
    assert estimate_prompt_tokens([""]) == 4
    assert estimate_prompt_tokens(["a" * 8, "b"]) == (2 + 4) + (1 + 4)


def test_output_estimate_rounds_up() -> None:
    assert [estimate_output_tokens(n) for n in (0, 1, 4, 5)] == [0, 1, 1, 2]
