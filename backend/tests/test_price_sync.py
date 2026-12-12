import json
from pathlib import Path
from typing import Any

import pytest

from app.chat.catalog import Catalog
from app.pricing.sync import SyncRefused, parse_listing, sync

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


ENTRY = {
    "id": "up/a",
    "input_price_per_1m": 0.2,
    "output_price_per_1m": 0.7,
    "price_currency": "USD",
    "pricing_basis": "tokens",
    "prices_are_estimates": True,
    "billing_policy": "provider_reported_with_catalog_fallback",
}


def listing(**fields: Any) -> dict[str, Any]:
    """The real response shape, parsed the way price-sync parses it (JSON numbers as Decimal)."""
    parsed = parse_listing(json.dumps({"data": [ENTRY | fields]}).encode())
    assert isinstance(parsed, dict)
    return parsed


@pytest.fixture
def path(tmp_path: Path) -> Path:
    p = tmp_path / "catalog.json"
    p.write_text(json.dumps(CATALOG, indent=2) + "\n")
    return p


def test_preview_leaves_file_identical_and_keeps_the_caveats(path: Path) -> None:
    before = path.read_bytes()
    lines = sync(path, listing(), apply=False)
    assert len(lines) == 2
    assert all("[estimated; billing: provider_reported_with_catalog_fallback]" in x for x in lines)
    assert path.read_bytes() == before


def test_apply_changes_only_prices_and_twice_is_noop(path: Path) -> None:
    assert len(sync(path, listing(), apply=True)) == 2
    after = json.loads(path.read_text())
    dep = after["models"][0]["deployments"][0]
    assert (dep["input_price_per_1m"], dep["output_price_per_1m"]) == ("0.2", "0.7")
    expected = json.loads(json.dumps(CATALOG))
    expected["models"][0]["deployments"][0] |= {
        "input_price_per_1m": "0.2",
        "output_price_per_1m": "0.7",
    }
    assert after == expected  # verified, currency and membership untouched
    written = path.read_bytes()
    assert sync(path, listing(), apply=True) == []
    assert path.read_bytes() == written


def test_numbers_are_decimal_not_binary_floats(path: Path) -> None:
    raw = ENTRY | {"input_price_per_1m": "@a", "output_price_per_1m": "@b"}
    text = (
        json.dumps({"data": [raw]})
        .replace('"@a"', "0.1000000000000000055511151231257827")
        .replace('"@b"', "1e-06")
    )
    sync(path, parse_listing(text.encode()), apply=True)
    dep = json.loads(path.read_text())["models"][0]["deployments"][0]
    assert dep["input_price_per_1m"] == "0.1000000000000000055511151231257827"
    assert dep["output_price_per_1m"] == "0.000001"


def test_a_zero_price_matches_a_zero_catalog_price(path: Path) -> None:
    sync(path, listing(input_price_per_1m=0.0, output_price_per_1m=0), apply=True)
    assert sync(path, listing(input_price_per_1m=0.0, output_price_per_1m=0), apply=True) == []


@pytest.mark.parametrize(
    "bad",
    [
        {"price_currency": "EUR"},
        {"price_currency": None},
        {"pricing_basis": "provider_reported"},
        {"pricing_basis": None},
        {"prices_are_estimates": None},
        {"prices_are_estimates": "yes"},
        {"input_price_per_1m": None},
        {"output_price_per_1m": "0.7"},
        {"input_price_per_1m": True},
        {"input_price_per_1m": -1},
        {"output_price_per_1m": 1e30},
    ],
)
def test_refusals_leave_file_unchanged(path: Path, bad: dict[str, Any]) -> None:
    before = path.read_bytes()
    with pytest.raises(SyncRefused):
        sync(path, listing(**bad), apply=True)
    assert path.read_bytes() == before


def test_missing_price_field_refuses(path: Path) -> None:
    entry = {k: v for k, v in ENTRY.items() if k != "output_price_per_1m"}
    with pytest.raises(SyncRefused):
        sync(path, {"data": [entry]}, apply=True)


@pytest.mark.parametrize("token", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_json_numbers_refuse(token: str) -> None:
    with pytest.raises(SyncRefused):
        parse_listing(f'{{"data": [{{"input_price_per_1m": {token}}}]}}'.encode())


def test_unlisted_duplicate_and_huge_entries_refuse(path: Path) -> None:
    before = path.read_bytes()
    with pytest.raises(SyncRefused):
        sync(path, {"data": []}, apply=True)
    with pytest.raises(SyncRefused):
        sync(path, {"data": [ENTRY, ENTRY]}, apply=True)
    huge = parse_listing(
        json.dumps({"data": [ENTRY | {"input_price_per_1m": "@"}]})
        .replace('"@"', "1e999999")
        .encode()
    )
    with pytest.raises(SyncRefused):
        sync(path, huge, apply=True)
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


def test_catalog_items_shape_syncs_and_a_partial_page_refuses(path: Path) -> None:
    """The catalog lists rows under "items", paged: a model absent from the page refuses."""
    page = parse_listing(json.dumps({"items": [ENTRY], "total": 845}).encode())
    assert len(sync(path, page, apply=False)) == 2
    before = path.read_bytes()
    with pytest.raises(SyncRefused, match="not listed"):
        sync(path, {"items": [ENTRY | {"id": "up/other"}], "total": 845}, apply=True)
    assert path.read_bytes() == before


def _run_main(monkeypatch: pytest.MonkeyPatch, path: Path, argv: list[str]) -> dict[str, Any]:
    """Run main() against a stub transport that records the request and answers with a page."""
    import httpx

    from app.pricing import sync as sync_module

    seen: dict[str, Any] = {}

    def fake_get(url: str, headers: dict[str, str], timeout: float) -> httpx.Response:
        seen.update(url=url, headers=headers)
        body = {"items": [ENTRY | {"id": "up/other"}]} if "catalog" in url else {"data": [ENTRY]}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", fake_get)
    monkeypatch.setattr(sync_module, "CATALOG_FILE", path)
    monkeypatch.setattr("sys.argv", ["sync", *argv])
    monkeypatch.setenv("KODIKROUTER_API_KEY", "secret-key")
    seen["rc"] = sync_module.main()
    return seen


def test_catalog_flag_sends_no_credentials_and_a_missing_model_writes_nothing(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = path.read_bytes()
    seen = _run_main(monkeypatch, path, ["--catalog", "--apply"])
    assert seen["url"].endswith("/v1/catalog/models")
    assert seen["headers"] == {}
    assert seen["rc"] == 1
    assert path.read_bytes() == before


def test_default_source_is_v1_models_with_the_bearer_key(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = _run_main(monkeypatch, path, ["--apply"])
    assert seen["url"].endswith("/v1/models")
    assert seen["headers"] == {"Authorization": "Bearer secret-key"}
    assert seen["rc"] == 0
