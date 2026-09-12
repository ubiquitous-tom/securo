"""What the candidate queue looks like over the wire."""
import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict


class SubscriptionCandidateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    merchant_key: str
    display_name: str
    currency: str
    account_id: Optional[uuid.UUID]
    cadence: str
    median_interval_days: int
    latest_amount: Decimal
    first_seen: date
    last_seen: date
    occurrence_count: int
    scores: dict[str, Any]
    status: str
    created_at: datetime
    #: The latest member charge's raw bank descriptor, when it says something
    #: `display_name` does not. `display_name` now prefers the payee, which is
    #: clearer for "RECURRING PAYMENT AUTHORIZED ON …" and *less* clear for a
    #: payee like "Fidelity" hiding "REINVESTMENT FIDELITY GOVERNMENT CASH
    #: RESERVES (FDRXX)". Carrying both loses neither. Read-time, not stored,
    #: so it cannot go stale against the transactions it describes.
    descriptor: Optional[str] = None


class DetectionSummary(BaseModel):
    created: int
    updated: int
    skipped: int


class SubscriptionConfirm(BaseModel):
    """Bill or watch — the choice the RFC leaves to the person, per candidate.

    `bill` joins the forecast. `watch` is tracked and price-watched but kept
    out of projections, for something already inside a budget line.
    """

    mode: Literal["bill", "watch"] = "bill"
    category_id: Optional[uuid.UUID] = None
