from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    DateTime,
    Dialect,
    ForeignKey,
    Integer,
    Text,
    TypeDecorator,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class Money(TypeDecorator[Decimal]):
    """Decimal stored as TEXT (`str(Decimal)`) so no float ever touches a price or cost."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Decimal | None, dialect: Dialect) -> str | None:
        return None if value is None else str(value)

    def process_result_value(self, value: str | None, dialect: Dialect) -> Decimal | None:
        return None if value is None else Decimal(value)


class ChatRequest(Base):
    """One row per chat call; NULL `outcome`/`finished_at` means still in flight."""

    __tablename__ = "chat_requests"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    key_id: Mapped[int | None] = mapped_column(ForeignKey("gateway_keys.id"), index=True)
    alias: Mapped[str | None] = mapped_column(Text, index=True)
    stream: Mapped[bool | None] = mapped_column(Boolean)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    deployment_id: Mapped[str | None] = mapped_column(Text)
    http_status: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str | None] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    usage_complete: Mapped[bool | None] = mapped_column(Boolean)


class DeploymentAttempt(Base):
    """One row per deployment tried; prices are copied so later catalog edits keep history exact."""

    __tablename__ = "deployment_attempts"
    __table_args__ = (
        UniqueConstraint("request_id", "attempt_no", name="uq_deployment_attempts_request_attempt"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    request_id: Mapped[str] = mapped_column(ForeignKey("chat_requests.id"))
    attempt_no: Mapped[int] = mapped_column(Integer)
    provider: Mapped[str] = mapped_column(Text)
    deployment_id: Mapped[str] = mapped_column(Text)
    upstream_model: Mapped[str] = mapped_column(Text)
    input_price_per_1m: Mapped[Decimal] = mapped_column(Money)
    output_price_per_1m: Mapped[Decimal] = mapped_column(Money)
    currency: Mapped[str] = mapped_column(Text)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    latency_ms: Mapped[int] = mapped_column(Integer)
    upstream_status: Mapped[int | None] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(Text)
    error_code: Mapped[str | None] = mapped_column(Text)
    injected: Mapped[bool] = mapped_column(Boolean)
    input_tokens: Mapped[int | None] = mapped_column(Integer)
    output_tokens: Mapped[int | None] = mapped_column(Integer)
    cost: Mapped[Decimal | None] = mapped_column(Money)
    usage_complete: Mapped[bool] = mapped_column(Boolean)
    # Gateway guesses when the provider reported no usage; never mixed with the reported fields.
    estimated_input_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_output_tokens: Mapped[int | None] = mapped_column(Integer)
    estimated_cost: Mapped[Decimal | None] = mapped_column(Money)


class RejectionCounter(Base):
    """Cumulative count per fixed error code of chat calls rejected before authentication."""

    __tablename__ = "rejection_counters"

    error_code: Mapped[str] = mapped_column(Text, primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    last_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
