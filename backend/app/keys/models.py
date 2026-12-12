from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.usage.models import Money


def utcnow() -> datetime:
    return datetime.now(UTC)


class GatewayKey(Base):
    __tablename__ = "gateway_keys"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    prefix: Mapped[str] = mapped_column(String(16))
    # SHA-256 hex digest; the secret itself is never stored.
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    rate_limit_per_minute: Mapped[int | None] = mapped_column(Integer)  # None: unlimited
    budget: Mapped[Decimal | None] = mapped_column(Money)  # spending cap in catalog currency


class BudgetHold(Base):
    """Cost reserved for one deployment of one chat call, charged against the key's budget.

    Held while the call is in flight and kept for good when the attempt's cost stays unknown
    (failure, timeout, missing usage, a request that never finalized); deleted once the cost is
    recorded or the deployment was never tried. An admin may release one explicitly; it then stays
    as the audit record and no longer counts.
    """

    __tablename__ = "budget_holds"

    id: Mapped[int] = mapped_column(primary_key=True)
    key_id: Mapped[int] = mapped_column(ForeignKey("gateway_keys.id"), index=True)
    request_id: Mapped[str] = mapped_column(Text, index=True)
    deployment_id: Mapped[str] = mapped_column(Text)
    amount: Mapped[Decimal] = mapped_column(Money)
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NULL: pre-0005
    # Set only by an admin's explicit release: the amount stops counting, the row stays as audit.
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    release_reason: Mapped[str | None] = mapped_column(Text)
