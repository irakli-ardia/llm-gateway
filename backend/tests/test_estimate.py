from app.usage.estimate import estimate_prompt_tokens


def test_estimate_arithmetic() -> None:
    assert estimate_prompt_tokens([]) == 0
    assert estimate_prompt_tokens([""]) == 4
    assert estimate_prompt_tokens(["a" * 8, "b"]) == (2 + 4) + (1 + 4)
