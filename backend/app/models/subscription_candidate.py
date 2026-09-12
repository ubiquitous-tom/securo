"""A proposal, not a decision.

Deliberately not a `reconciliation_suggestions` row. That table's unique key
is one transaction against one expectation that already exists; a detection
candidate is N transactions proposing a series that does not exist yet, and
forcing it into that shape would mean either N suggestions for one proposal or
a null expectation id on every row.
"""
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Optional

from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.sql import func
from sqlalchemy.types import JSON

from app.core.database import Base

_Json = JSON().with_variant(JSONB(), "postgresql")


class SubscriptionCandidate(Base):
    __tablename__ = "subscription_candidates"
    __table_args__ = (
        CheckConstraint(
            "status IN ('pending', 'confirmed', 'declined')",
            name="ck_subscription_candidate_status",
        ),
        # Re-running detection updates the proposal it made last time instead
        # of stacking a second one. Currency is in the key because the same
        # merchant billed in two currencies is two subscriptions.
        UniqueConstraint(
            "workspace_id", "merchant_key", "currency",
            name="uq_subscription_candidate_merchant",
        ),
        Index("ix_subscription_candidates_queue", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    #: The normalized grouping key, or `payee:<uuid>` when a payee was set.
    merchant_key: Mapped[str] = mapped_column(String(200))
    #: What to show a person: the most recent raw descriptor, untouched.
    display_name: Mapped[str] = mapped_column(String(200))
    currency: Mapped[str] = mapped_column(String(3))
    account_id: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("accounts.id", ondelete="SET NULL"), nullable=True
    )
    cadence: Mapped[str] = mapped_column(String(16))
    median_interval_days: Mapped[int] = mapped_column(Integer)
    latest_amount: Mapped[Decimal] = mapped_column(Numeric(precision=15, scale=2))
    first_seen: Mapped[date] = mapped_column(Date)
    last_seen: Mapped[date] = mapped_column(Date)
    occurrence_count: Mapped[int] = mapped_column(Integer)
    #: Named signals, not one percentage: "12 charges, 30-day gaps, amounts
    #: within 2%" is a thing a person can judge. "87%" is not.
    scores: Mapped[dict[str, Any]] = mapped_column(_Json, default=dict)
    status: Mapped[str] = mapped_column(
        String(12), default="pending", server_default="pending"
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_by: Mapped[Optional[uuid.UUID]] = mapped_column(
        UUID(as_uuid=True), ForeignKey("users.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class SubscriptionCandidateTransaction(Base):
    """The charges that justify a proposal.

    Composite primary key rather than a surrogate id: the only thing this row
    says is "this charge is in that group", and saying it twice is a bug the
    key can prevent for free.
    """

    __tablename__ = "subscription_candidate_transactions"

    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("subscription_candidates.id", ondelete="CASCADE"),
        primary_key=True,
    )
    transaction_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("transactions.id", ondelete="CASCADE"),
        primary_key=True,
    )
