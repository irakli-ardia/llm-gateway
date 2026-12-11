"""Orders an alias's deployments before the router tries them (each at most once)."""

from weakref import WeakKeyDictionary

from sqlalchemy import Engine

from app.chat.catalog import CatalogModel, Deployment

# alias → requests seen; in memory and per worker, like the breaker
_turns: "WeakKeyDictionary[Engine, dict[str, int]]" = WeakKeyDictionary()


def order(engine: Engine, model: CatalogModel) -> list[Deployment]:
    deployments = model.deployments
    if model.strategy == "cheapest":  # stable: equal prices keep catalog order
        return sorted(deployments, key=lambda d: d.input_price_per_1m + d.output_price_per_1m)
    if model.strategy == "round-robin":
        turns = _turns.setdefault(engine, {})
        turn = turns.get(model.alias, 0)
        turns[model.alias] = turn + 1
        start = turn % len(deployments)
        return deployments[start:] + deployments[:start]
    return deployments
