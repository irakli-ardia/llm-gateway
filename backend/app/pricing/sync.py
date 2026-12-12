"""Price sync: preview or apply upstream prices to catalog.json; never touches anything else."""

import json
import os
import stat
import sys
import tempfile
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from app.chat.catalog import CATALOG_FILE, Catalog

MODELS_URL = "https://api.kodikrouter.ru/v1/models"
# Second source: unauthenticated, rows under "items" (not "data"), paged.
CATALOG_URL = "https://api.kodikrouter.ru/v1/catalog/models"


class SyncRefused(Exception):
    pass


def _reject_constant(name: str) -> None:
    raise SyncRefused("upstream JSON has a non-finite number")


def parse_listing(raw: bytes) -> object:
    """Prices are JSON numbers: read them as Decimal, never through binary floats."""
    return json.loads(raw, parse_float=Decimal, parse_constant=_reject_constant)


def _decimal(value: object) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (Decimal, int)):
        raise SyncRefused("upstream price is missing or not a number")
    price = Decimal(value)
    if not price.is_finite() or price < 0:
        raise SyncRefused("upstream price must be finite and nonnegative")
    if price.adjusted() > 9:  # also keeps format(..., "f") from expanding a huge exponent
        raise SyncRefused("upstream price is implausibly large")
    return price


def _upstream_prices(entry: dict[str, Any], currency: str) -> tuple[Decimal, Decimal, str]:
    """Input and output price per 1M tokens plus the caveat the upstream attaches to them."""
    if entry.get("price_currency") != currency:
        raise SyncRefused("currency mismatch")
    if entry.get("pricing_basis") != "tokens":
        raise SyncRefused("price units not stated as per-token")
    estimate = entry.get("prices_are_estimates")
    if not isinstance(estimate, bool):
        raise SyncRefused("upstream does not say whether prices are estimates")
    policy = entry.get("billing_policy") or "unstated"
    caveat = f"{'estimated' if estimate else 'exact'}; billing: {policy}"
    return (
        _decimal(entry.get("input_price_per_1m")),
        _decimal(entry.get("output_price_per_1m")),
        caveat,
    )


def sync(catalog_path: Path, listing: object, *, apply: bool) -> list[str]:
    """Return one line per changed price; with apply, write them. Refusals write nothing."""
    raw = json.loads(catalog_path.read_bytes())
    catalog = Catalog.model_validate(raw)
    data = None
    if isinstance(listing, dict):
        data = listing.get("data") if "data" in listing else listing.get("items")
    if not isinstance(data, list):
        raise SyncRefused("upstream list has no data or items array")
    entries = [e for e in data if isinstance(e, dict)]
    by_id = {e.get("id"): e for e in entries}
    if len(by_id) != len(entries):
        raise SyncRefused("upstream list repeats a model id")
    changes: list[str] = []
    for model in raw["models"]:
        for dep in model["deployments"]:
            if dep["provider"] != "kodikrouter":
                continue
            entry = by_id.get(dep["upstream_model"])
            if entry is None:
                raise SyncRefused(f"{dep['id']}: upstream model not listed")
            price_in, price_out, caveat = _upstream_prices(entry, catalog.currency)
            new = {"input_price_per_1m": price_in, "output_price_per_1m": price_out}
            for field, price in new.items():
                if Decimal(dep[field]) != price:
                    changes.append(f"{dep['id']} {field}: {dep[field]} -> {price} [{caveat}]")
                    dep[field] = format(price, "f")
    try:
        Catalog.model_validate(raw)
    except ValueError as exc:  # pydantic's ValidationError: a result that fails validation
        raise SyncRefused("result fails catalog validation") from exc
    if apply and changes:
        fd, tmp = tempfile.mkstemp(dir=catalog_path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(raw, indent=2) + "\n")
            os.chmod(tmp, stat.S_IMODE(catalog_path.stat().st_mode))  # mkstemp makes it 0600
            os.replace(tmp, catalog_path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
    return changes


def main() -> int:
    apply = "--apply" in sys.argv[1:]
    key = os.environ.get("KODIKROUTER_API_KEY", "")
    url, headers = MODELS_URL, {"Authorization": f"Bearer {key}"}
    if "--catalog" in sys.argv[1:]:
        url, headers = CATALOG_URL, {}
    try:
        response = httpx.get(url, headers=headers, timeout=30)
        response.raise_for_status()
        changes = sync(CATALOG_FILE, parse_listing(response.content), apply=apply)
    except (SyncRefused, httpx.HTTPError, ValueError) as exc:
        print(
            f"price-sync refused: {type(exc).__name__}: {exc}"
            if isinstance(exc, SyncRefused)
            else f"price-sync failed: {type(exc).__name__}",
            file=sys.stderr,
        )
        return 1
    print("\n".join(changes) or "no price changes")
    print("applied" if apply and changes else "preview only; nothing written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
