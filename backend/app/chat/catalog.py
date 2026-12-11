"""The versioned model catalog: aliases → ordered deployments, validated at startup."""

import logging
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

CATALOG_FILE = Path(__file__).resolve().parents[2] / "catalog.json"
logger = logging.getLogger(__name__)


def _price(value: object) -> Decimal:
    # JSON numbers are rejected: a float may already have lost precision before we see it.
    if not isinstance(value, str):
        raise ValueError("price must be a decimal string")
    try:
        price = Decimal(value)
    except InvalidOperation:
        raise ValueError("price is not a decimal") from None
    if not price.is_finite() or price < 0:
        raise ValueError("price must be finite and nonnegative")
    return price


Price = Annotated[Decimal, BeforeValidator(_price)]


class Deployment(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str = Field(min_length=1)
    provider: Literal["kodikrouter", "openai-compat"]
    upstream_model: str = Field(min_length=1)
    input_price_per_1m: Price
    output_price_per_1m: Price


class CatalogModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    alias: str = Field(min_length=1)
    strategy: Literal["ordered", "cheapest", "round-robin"] = "ordered"
    deployments: list[Deployment] = Field(min_length=1)


class Catalog(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    verified: bool
    currency: str = Field(min_length=1)
    models: list[CatalogModel] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_ids(self) -> "Catalog":
        aliases = [m.alias for m in self.models]
        ids = [d.id for m in self.models for d in m.deployments]
        if len(set(aliases)) != len(aliases):
            raise ValueError("duplicate alias")
        if len(set(ids)) != len(ids):
            raise ValueError("duplicate deployment id")
        return self

    def model(self, alias: str) -> CatalogModel | None:
        return next((m for m in self.models if m.alias == alias), None)

    def deployments(self, alias: str) -> list[Deployment] | None:
        model = self.model(alias)
        return model.deployments if model else None


def load_catalog(path: Path = CATALOG_FILE) -> Catalog:
    catalog = Catalog.model_validate_json(path.read_bytes())
    if not catalog.verified:
        logger.warning("Catalog is unverified: model IDs, prices and currency are provisional.")
    return catalog
