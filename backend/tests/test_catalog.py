import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from app.chat.catalog import load_catalog


def deployment(id_: str, **overrides: Any) -> dict[str, Any]:
    return {
        "id": id_,
        "provider": "kodikrouter",
        "upstream_model": "vendor/model",
        "input_price_per_1m": "0.15",
        "output_price_per_1m": "0.6",
        **overrides,
    }


def write(tmp_path: Path, models: list[dict[str, Any]]) -> Path:
    path = tmp_path / "catalog.json"
    path.write_text(json.dumps({"verified": True, "currency": "USD", "models": models}))
    return path


def one_alias(tmp_path: Path, deployments: list[dict[str, Any]]) -> Path:
    return write(tmp_path, [{"alias": "a", "deployments": deployments}])


def test_shipped_catalog_loads_and_warns_unverified(caplog: pytest.LogCaptureFixture) -> None:
    catalog = load_catalog()
    assert not catalog.verified
    assert "unverified" in caplog.text
    assert [d.id for d in catalog.deployments("smart-chat") or []] == [
        "smart-chat-primary",
        "smart-chat-fallback",
    ]


def test_valid_catalog_keeps_exact_decimal_prices(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    catalog = load_catalog(one_alias(tmp_path, [deployment("d1", input_price_per_1m="0.0000001")]))
    [d1] = catalog.deployments("a") or []
    assert d1.input_price_per_1m == Decimal("0.0000001")
    assert catalog.deployments("missing") is None
    assert "unverified" not in caplog.text


@pytest.mark.parametrize(
    "deployments",
    [
        [deployment("d1", input_price_per_1m="NaN")],
        [deployment("d1", input_price_per_1m="Infinity")],
        [deployment("d1", output_price_per_1m="-0.01")],
        [deployment("d1", input_price_per_1m="abc")],
        [deployment("d1", input_price_per_1m=0.15)],
        [deployment("d1"), deployment("d1")],
        [],
        [deployment("d1", provider="openai")],
    ],
    ids=[
        "nan",
        "infinity",
        "negative",
        "not-decimal",
        "json-number",
        "dup-id",
        "empty",
        "provider",
    ],
)
def test_invalid_catalog_is_rejected(tmp_path: Path, deployments: list[dict[str, Any]]) -> None:
    with pytest.raises(ValidationError):
        load_catalog(one_alias(tmp_path, deployments))


def test_duplicate_alias_is_rejected(tmp_path: Path) -> None:
    model = {"alias": "a", "deployments": [deployment("d1")]}
    with pytest.raises(ValidationError, match="duplicate alias"):
        load_catalog(write(tmp_path, [model, model]))
