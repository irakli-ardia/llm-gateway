"""Price sync: preview or apply upstream prices to catalog.json; never touches anything else."""

import json
import os
import stat
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

import httpx

from app.chat.catalog import CATALOG_FILE, Catalog

MODELS_URL = "https://api.kodikrouter.ru/v1/models"
_UNITS = {"per_1m_tokens": Decimal(1), "per_token": Decimal(1_000_000)}


class SyncRefused(Exception):
    pass


def _decimal(value: object) -> Decimal:
    if not isinstance(value, str):
        raise SyncRefused("upstream price is not a decimal string")
    try:
        price = Decimal(value)
    except InvalidOperation:
        raise SyncRefused("upstream price is not a decimal") from None
    if not price.is_finite() or price < 0:
        raise SyncRefused("upstream price must be finite and nonnegative")
    if price.adjusted() > 9:  # also keeps format(..., "f") from expanding a huge exponent
        raise SyncRefused("upstream price is implausibly large")
    return price


def _upstream_prices(entry: object, currency: str) -> tuple[Decimal, Decimal]:
    pricing = entry.get("pricing") if isinstance(entry, dict) else None
    if not isinstance(pricing, dict):
        raise SyncRefused("upstream entry has no pricing")
    if pricing.get("currency") != currency:
        raise SyncRefused("currency mismatch")
    scale = _UNITS.get(str(pricing.get("unit")))
    if scale is None:
        raise SyncRefused("price units not stated")
    return _decimal(pricing.get("input")) * scale, _decimal(pricing.get("output")) * scale


def sync(catalog_path: Path, listing: object, *, apply: bool) -> list[str]:
    """Return one line per changed price; with apply, write them. Refusals write nothing."""
    raw = json.loads(catalog_path.read_bytes())
    catalog = Catalog.model_validate(raw)
    data = listing.get("data") if isinstance(listing, dict) else None
    if not isinstance(data, list):
        raise SyncRefused("upstream list has no data array")
    by_id = {e.get("id"): e for e in data if isinstance(e, dict)}
    changes: list[str] = []
    for model in raw["models"]:
        for dep in model["deployments"]:
            if dep["provider"] != "kodikrouter":
                continue
            entry = by_id.get(dep["upstream_model"])
            if entry is None:
                raise SyncRefused(f"{dep['id']}: upstream model not listed")
            new = dict(
                zip(
                    ("input_price_per_1m", "output_price_per_1m"),
                    _upstream_prices(entry, catalog.currency),
                    strict=True,
                )
            )
            for field, price in new.items():
                if Decimal(dep[field]) != price:
                    changes.append(f"{dep['id']} {field}: {dep[field]} -> {price}")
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
    try:
        response = httpx.get(MODELS_URL, headers={"Authorization": f"Bearer {key}"}, timeout=30)
        response.raise_for_status()
        changes = sync(CATALOG_FILE, response.json(), apply=apply)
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
