import json
from pathlib import Path
from typing import Any

import pytest

from app.chat.catalog import Catalog
from app.pricing.sync import SyncRefused, sync

CATALOG = {
    "verified": False,
    "currency": "USD",
    "models": [
        {
            "alias": "smart-chat",
            "deployments": [
                {
                    "id": "d1",
                    "provider": "kodikrouter",
                    "upstream_model": "up/a",
                    "input_price_per_1m": "0.15",
                    "output_price_per_1m": "0.60",
                }
            ],
        }
    ],
}


def listing(**pricing: Any) -> dict[str, Any]:
    base = {"currency": "USD", "unit": "per_1m_tokens", "input": "0.20", "output": "0.70"}
    return {"data": [{"id": "up/a", "pricing": base | pricing}]}


@pytest.fixture
def path(tmp_path: Path) -> Path:
    p = tmp_path / "catalog.json"
    p.write_text(json.dumps(CATALOG, indent=2) + "\n")
    return p


def test_preview_leaves_file_identical(path: Path) -> None:
    before = path.read_bytes()
    assert len(sync(path, listing(), apply=False)) == 2
    assert path.read_bytes() == before


def test_apply_changes_only_prices_and_twice_is_noop(path: Path) -> None:
    assert len(sync(path, listing(), apply=True)) == 2
    after = json.loads(path.read_text())
    dep = after["models"][0]["deployments"][0]
    assert (dep["input_price_per_1m"], dep["output_price_per_1m"]) == ("0.20", "0.70")
    expected = json.loads(json.dumps(CATALOG))
    expected["models"][0]["deployments"][0] |= {
        "input_price_per_1m": "0.20",
        "output_price_per_1m": "0.70",
    }
    assert after == expected  # verified, currency and membership untouched
    written = path.read_bytes()
    assert sync(path, listing(), apply=True) == []
    assert path.read_bytes() == written


def test_per_token_units_are_scaled(path: Path) -> None:
    sync(path, listing(unit="per_token", input="0.0000002", output="0.0000007"), apply=True)
    dep = json.loads(path.read_text())["models"][0]["deployments"][0]
    assert dep["input_price_per_1m"] == "0.2000000"


@pytest.mark.parametrize(
    "bad",
    [
        {"currency": "EUR"},
        {"unit": None},
        {"unit": "per_furlong"},
        {"input": "abc"},
        {"input": 0.2},
        {"input": "-1"},
        {"output": "NaN"},
    ],
)
def test_refusals_leave_file_unchanged(path: Path, bad: dict[str, Any]) -> None:
    before = path.read_bytes()
    with pytest.raises(SyncRefused):
        sync(path, listing(**bad), apply=True)
    assert path.read_bytes() == before


def test_unlisted_model_and_huge_price_refuse(path: Path) -> None:
    before = path.read_bytes()
    with pytest.raises(SyncRefused):
        sync(path, {"data": []}, apply=True)
    with pytest.raises(SyncRefused):
        sync(path, listing(input="1e999999"), apply=True)
    assert path.read_bytes() == before


def test_apply_keeps_existing_permissions(path: Path) -> None:
    path.chmod(0o644)
    assert sync(path, listing(), apply=True)
    assert path.stat().st_mode & 0o7777 == 0o644


def test_failed_result_validation_refuses_and_writes_nothing(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No price input can make the result invalid (the price rules match the validator's), so
    the second, post-edit validation is made to fail with the validator's own real error."""
    real = Catalog.model_validate
    calls = 0

    def second_call_fails(obj: Any, **kwargs: Any) -> Catalog:
        nonlocal calls
        calls += 1
        return real(obj if calls == 1 else {}, **kwargs)  # {} is rejected by the real validator

    monkeypatch.setattr(Catalog, "model_validate", second_call_fails)
    before = path.read_bytes()
    with pytest.raises(SyncRefused, match="validation"):
        sync(path, listing(), apply=True)
    assert calls == 2
    assert path.read_bytes() == before
