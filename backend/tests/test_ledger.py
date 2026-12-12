from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Barrier, Thread

from alembic.autogenerate import compare_metadata
from alembic.command import downgrade, upgrade
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Engine, create_engine, func, inspect, select, text
from sqlalchemy.orm import Session

import app.keys.models  # noqa: F401  (registers gateway_keys on Base.metadata)
from app.db import Base, make_engine
from app.seed import ALEMBIC_INI
from app.usage.cost import cost
from app.usage.ledger import count_rejection, finish_request, record_attempt, start_request
from app.usage.models import ChatRequest, DeploymentAttempt, RejectionCounter

PRICE_IN, PRICE_OUT = Decimal("0.15"), Decimal("0.6")


def attempt(no: int, tokens: tuple[int, int] | None, outcome: str = "error") -> DeploymentAttempt:
    now = datetime.now(UTC)
    return DeploymentAttempt(
        request_id="req-1",
        attempt_no=no,
        provider="kodikrouter",
        deployment_id=f"dep-{no}",
        upstream_model="m",
        input_price_per_1m=PRICE_IN,
        output_price_per_1m=PRICE_OUT,
        currency="USD",
        started_at=now,
        finished_at=now,
        latency_ms=5,
        upstream_status=503 if outcome == "error" else 200,
        outcome=outcome,
        injected=False,
        input_tokens=None if tokens is None else tokens[0],
        output_tokens=None if tokens is None else tokens[1],
    )


def finish(engine: Engine, final: DeploymentAttempt | None) -> bool:
    return finish_request(
        engine,
        "req-1",
        outcome="success",
        http_status=200,
        latency_ms=12,
        deployment_id="dep-2",
        final_attempt=final,
    )


def test_cost_is_exact_and_unknown_usage_stays_unknown() -> None:
    assert cost(1234, 567, Decimal("0.075"), Decimal("1.3")) == Decimal("0.00082965")
    assert cost(0, 0, PRICE_IN, PRICE_OUT) == 0
    assert cost(None, 10, PRICE_IN, PRICE_OUT) is None
    assert cost(10, None, PRICE_IN, PRICE_OUT) is None


def test_cost_is_exact_beyond_28_digits() -> None:
    price = Decimal("1." + "0" * 28 + "1")  # 30 significant digits
    assert cost(1, 0, price, Decimal(0)) == Decimal("0.00000" + "1" + "0" * 28 + "1")


def test_migration_matches_models(db: Path) -> None:
    engine = make_engine(db)
    try:
        with engine.connect() as connection:
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
    finally:
        engine.dispose()


def test_sub_cent_costs_sum_exactly_after_round_trip(db: Path) -> None:
    engine = make_engine(db)
    try:
        start_request(engine, "req-1", None, "smart-chat", False)
        record_attempt(engine, attempt(1, (7, 3)))
        assert finish(engine, attempt(2, (11, 13), "success"))
        with Session(engine) as session:
            costs = session.scalars(select(DeploymentAttempt.cost)).all()
            stored = session.execute(text("SELECT cost FROM deployment_attempts")).scalars().all()
        expected = [Decimal("0.00000285"), Decimal("0.00000945")]
        assert sorted(c for c in costs if c is not None) == expected
        assert sum(c for c in costs if c is not None) == Decimal("0.0000123")
        assert sorted(stored) == [str(c) for c in expected]  # TEXT, never a float
    finally:
        engine.dispose()


def test_finish_twice_finalizes_once_with_one_final_attempt(db: Path) -> None:
    engine = make_engine(db)
    try:
        start_request(engine, "req-1", None, "smart-chat", True)
        assert finish(engine, attempt(1, (1, 1), "success"))
        assert not finish_request(
            engine,
            "req-1",
            outcome="cancelled",
            http_status=200,
            latency_ms=99,
            final_attempt=attempt(2, None, "cancelled"),
        )
        with Session(engine) as session:
            row = session.get_one(ChatRequest, "req-1")
            attempts = session.scalars(select(DeploymentAttempt)).all()
        assert (row.outcome, row.latency_ms, row.usage_complete) == ("success", 12, True)
        assert [a.attempt_no for a in attempts] == [1]
    finally:
        engine.dispose()


def test_reported_zero_usage_differs_from_absent_usage(db: Path) -> None:
    engine = make_engine(db)
    try:
        start_request(engine, "req-1", None, "smart-chat", False)
        record_attempt(engine, attempt(1, None))
        assert finish(engine, attempt(2, (0, 0), "success"))
        with Session(engine) as session:
            row = session.get_one(ChatRequest, "req-1")
            absent, zero = session.scalars(
                select(DeploymentAttempt).order_by(DeploymentAttempt.attempt_no)
            ).all()
        assert (absent.input_tokens, absent.cost, absent.usage_complete) == (None, None, False)
        assert (zero.input_tokens, zero.cost, zero.usage_complete) == (0, Decimal(0), True)
        assert row.usage_complete is False  # one unknown attempt makes the request incomplete
    finally:
        engine.dispose()


def stored_attempt(engine: Engine, no: int) -> DeploymentAttempt:
    with Session(engine) as session:
        return session.scalars(
            select(DeploymentAttempt).where(DeploymentAttempt.attempt_no == no)
        ).one()


def test_estimates_sit_beside_null_reported_usage(db: Path) -> None:
    engine = make_engine(db)
    try:
        start_request(engine, "req-1", None, "smart-chat", False)
        estimated = attempt(1, None, "success")
        estimated.estimated_input_tokens, estimated.estimated_output_tokens = 1000, 500
        assert finish(engine, estimated)
        row = stored_attempt(engine, 1)
        assert (row.input_tokens, row.output_tokens, row.cost) == (None, None, None)
        assert row.usage_complete is False
        assert (row.estimated_input_tokens, row.estimated_output_tokens) == (1000, 500)
        assert row.estimated_cost == Decimal("0.00045")
    finally:
        engine.dispose()


def test_estimates_are_dropped_when_usage_was_reported(db: Path) -> None:
    engine = make_engine(db)
    try:
        start_request(engine, "req-1", None, "smart-chat", False)
        reported = attempt(1, (10, 5), "success")
        reported.estimated_input_tokens, reported.estimated_output_tokens = 99, 99
        assert finish(engine, reported)
        row = stored_attempt(engine, 1)
        assert row.cost == Decimal("0.0000045")
        assert (row.estimated_input_tokens, row.estimated_output_tokens) == (None, None)
        assert row.estimated_cost is None
    finally:
        engine.dispose()


def test_estimated_columns_migrate_up_and_down(tmp_path: Path) -> None:
    config = Config(ALEMBIC_INI)
    config.attributes["db_path"] = tmp_path / "m.db"
    upgrade(config, "head")
    engine = make_engine(tmp_path / "m.db")
    cols = {"estimated_input_tokens", "estimated_output_tokens", "estimated_cost"}
    assert cols <= {c["name"] for c in inspect(engine).get_columns("deployment_attempts")}
    downgrade(config, "0003")
    assert not cols & {
        c["name"]
        for c in inspect(make_engine(tmp_path / "m.db")).get_columns("deployment_attempts")
    }
    engine.dispose()


def counts(engine: Engine) -> dict[str, int]:
    with Session(engine) as session:
        return {r.error_code: r.count for r in session.scalars(select(RejectionCounter))}


def test_rejection_counter_migrates_and_keeps_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    config = Config(ALEMBIC_INI)
    config.attributes["db_path"] = path
    upgrade(config, "0005")
    tables = ("chat_requests", "deployment_attempts", "budget_holds")
    plain = create_engine(f"sqlite:///{path}")  # foreign keys off: seed without a key row
    with plain.begin() as conn:
        conn.exec_driver_sql(
            "insert into chat_requests (id, started_at, outcome) values ('r1', '2026-01-01', 'x')"
        )
        conn.exec_driver_sql(
            "insert into budget_holds (key_id, request_id, deployment_id, amount)"
            " values (1, 'r1', 'd', '0.5')"
        )
        conn.exec_driver_sql(
            "insert into deployment_attempts (request_id, attempt_no, provider, deployment_id,"
            " upstream_model, input_price_per_1m, output_price_per_1m, currency, started_at,"
            " finished_at, latency_ms, outcome, injected, usage_complete) values ('r1', 1, 'p',"
            " 'd', 'm', '1', '1', 'USD', '2026-01-01', '2026-01-01', 1, 'ok', 0, 0)"
        )

    def dump() -> list[list[tuple[object, ...]]]:
        with plain.connect() as conn:
            return [list(conn.exec_driver_sql(f"select * from {t}")) for t in tables]

    before = dump()
    upgrade(config, "head")
    assert dump() == before and all(before)
    insp = inspect(plain)
    assert {c["name"] for c in insp.get_columns("rejection_counters")} == {
        "error_code",
        "count",
        "last_at",
    }
    assert insp.get_pk_constraint("rejection_counters")["constrained_columns"] == ["error_code"]
    downgrade(config, "0005")
    assert "rejection_counters" not in inspect(plain).get_table_names()
    assert dump() == before
    plain.dispose()


def test_concurrent_increments_from_two_engines_lose_none(db: Path) -> None:
    engines = [make_engine(db), make_engine(db)]
    barrier = Barrier(8)

    def work(engine: Engine) -> None:
        barrier.wait()
        for _ in range(50):
            count_rejection(engine, "invalid_api_key")

    threads = [Thread(target=work, args=(engines[i % 2],)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert counts(engines[0]) == {"invalid_api_key": 400}
    for e in engines:
        e.dispose()


def test_count_persists_across_a_new_engine(db: Path) -> None:
    first = make_engine(db)
    count_rejection(first, "too_many_failed_attempts")
    count_rejection(first, "too_many_failed_attempts")
    first.dispose()
    second = make_engine(db)
    assert counts(second) == {"too_many_failed_attempts": 2}
    second.dispose()


def test_codes_outside_the_fixed_set_collapse_into_other(db: Path) -> None:
    engine = make_engine(db)
    for code in [f"attacker-{i}" for i in range(500)] + [None, "", "INVALID_API_KEY"]:
        count_rejection(engine, code)
    for code in ("invalid_api_key", "too_many_failed_attempts", "invalid_request_error", "other"):
        count_rejection(engine, code)
    with Session(engine) as session:
        assert session.scalar(select(func.count()).select_from(RejectionCounter)) == 4
        assert session.scalar(select(func.count()).select_from(ChatRequest)) == 0
    assert counts(engine)["other"] == 504
    engine.dispose()
