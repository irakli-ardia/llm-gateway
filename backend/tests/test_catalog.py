import json
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.chat.catalog import load_catalog
from app.config import Settings
from app.main import create_app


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
    deployments = catalog.deployments("smart-chat") or []
    assert [(d.id, d.upstream_model) for d in deployments] == [
        ("smart-chat-primary", "liquid/lfm-3-1.7b:free"),
        ("smart-chat-fallback", "recursive/flint-v1.1:free"),
    ]
    # Free-labelled models with estimated zero catalog prices, not guaranteed zero billing
    assert [(d.input_price_per_1m, d.output_price_per_1m) for d in deployments] == [
        (Decimal(0), Decimal(0))
    ] * 2


def test_app_starts_on_the_shipped_catalog(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Production startup validates backend/catalog.json; undo the autouse test catalog here."""
    monkeypatch.setattr("app.main.load_catalog", load_catalog)
    monkeypatch.setattr("app.chat.catalog.load_catalog", load_catalog)
    app = create_app(Settings("upstream-test-key", "admin-test-token", db))
    with TestClient(app):
        shipped = load_catalog()
        assert app.state.catalog == shipped
        assert [d.id for d in shipped.deployments("smart-chat") or []] == [
            "smart-chat-primary",
            "smart-chat-fallback",
        ]


def test_test_override_keeps_explicit_paths_and_defaults_to_the_fixture(tmp_path: Path) -> None:
    from app.chat import catalog as module

    [only] = module.load_catalog(one_alias(tmp_path, [deployment("d1")])).deployments("a") or []
    assert only.id == "d1"  # an explicitly supplied catalog is never replaced
    [primary, _] = module.load_catalog().deployments("smart-chat") or []
    assert primary.input_price_per_1m == Decimal("0.15")  # the default is the fixed test catalog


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
