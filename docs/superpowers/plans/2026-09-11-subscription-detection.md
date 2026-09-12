# Subscription Detection & Price-Change Tracking Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Find repeating charges in a workspace's transaction history, offer them as subscriptions the person confirms or rejects, and notice when a confirmed subscription's price changes.

**Architecture:** Two independent halves. *Detection* is a session-bound service over two new pure modules (a merchant-string normalizer and a periodicity classifier); it writes `subscription_candidates` rows that a person accepts into an ordinary `RecurringTransaction`. *Price tracking* adds one fallback query to `recurring_match_service.find_bill_for_incoming` that accepts an amount within ±25% — but only for rows flagged `is_subscription` — then updates the stored amount and writes a `price_changed` row to the existing `reconciliation_events` stream. `reconciliation_engine.evaluate` is not modified.

**Tech Stack:** FastAPI · SQLAlchemy 2.0 async (`Mapped`/`mapped_column`) · Alembic · Postgres (JSONB) · pytest + pytest-asyncio (`asyncio_mode = "auto"`) on SQLite in-memory · React 18 + TypeScript + TanStack Query + Tailwind · vitest + @testing-library/react

**Spec:** `docs/rfc-subscription-detection.md` — read it before Task 1. The plan argues from it; where they disagree, the spec wins and the plan is wrong.

## Global Constraints

- **Never modify `reconciliation_engine.evaluate`.** The tolerance path reuses it by overriding one field on the `Expectation` it passes in.
- **Ordinary (non-subscription) bills must keep exact-amount matching.** Task 8 carries the regression test that pins this. `find_placeholder_for_incoming` is not touched at all.
- **Migration is `090`, `down_revision = "089"`.** One revision for both tables and all six columns. `revision`/`down_revision` are bare numeric strings in this repo, not hashes.
- **Every new i18n key goes into all 15 locale files** — `de el en es fr hi it ja nl pl pt-BR pt-PT ru sk uk`. English copy verbatim in the other 14. `src/locales/i18n.test.ts` asserts parity in *both* directions and will fail 14 tests otherwise.
- **The recurring router has no module gate** and must not gain one — `backend/app/api/recurring_transactions.py` authorizes on workspace membership only. Reads use `Depends(current_workspace)`, writes use `Depends(current_writable_workspace)`.
- **Cadence names are exactly the six `RecurringTransaction.frequency` values:** `weekly biweekly monthly quarterly semiannual yearly`.
- **Detection reads `Transaction.date`, never `Transaction.effective_date`** (the latter is shifted to credit-card bill due dates and would distort the gaps).
- Backend tests: `cd backend && uv run --extra dev pytest <path> -q`. `pytest` is an optional dev dependency and is **not** installed in the Docker image — do not run tests via `docker compose exec`.
- Frontend tests: `cd frontend && npx vitest run <path>`.
- CI gates every task must leave green: `ruff check .`, `ty check .`, `pytest -W error --cov-fail-under=60`, `uv lock --check`, `npm run lint -- --max-warnings=0`, `npm run build`, `npm test`. `-W error` means a `DeprecationWarning` fails the suite — use `datetime.now(timezone.utc)`, never `datetime.utcnow()`.

## File Structure

**Create (backend)**
- `app/services/subscription_periodicity.py` — pure: gaps, cadence classification, amount variation. No session, no models.
- `app/models/subscription_candidate.py` — `SubscriptionCandidate`, `SubscriptionCandidateTransaction`.
- `app/schemas/subscription_candidate.py` — read/confirm schemas.
- `app/services/subscription_detection_service.py` — session-bound: query, group, gate, upsert.
- `alembic/versions/090_subscription_candidates.py`
- `tests/test_subscription_periodicity.py`, `tests/test_subscription_detection.py`, `tests/test_subscription_api.py`, `tests/test_subscription_price_change.py`

**Modify (backend)**
- `app/services/text_similarity.py` — add `merchant_key`.
- `app/models/recurring_transaction.py` — six columns.
- `app/models/reconciliation.py` — widen the `action` CHECK.
- `app/models/__init__.py` — register the new models.
- `app/api/recurring_transactions.py` — five routes.
- `app/schemas/recurring_transaction.py` — expose the new fields.
- `app/services/recurring_match_service.py` — tolerance fallback + `apply_price_change`.
- `app/services/connection_service.py:~2058`, `app/services/import_service.py:~914` — one added call each.
- `app/services/dashboard_service.py:~92`, `app/services/transaction_calendar_service.py:~454` — one added predicate each.

**Create (frontend)**
- `src/components/detected-subscriptions.tsx` + `.test.tsx`
- `src/components/price-change-badge.tsx` + `.test.tsx`

**Modify (frontend)**
- `src/types/index.ts`, `src/lib/api.ts`, `src/pages/recurring.tsx`, `src/pages/reconciliation-history.tsx`, all 15 `src/locales/*.json`.

The split is by responsibility, not layer: the pure periodicity module is separate from the detection service because the codebase already draws that line (`reconciliation_engine` holds no session; `reconciliation_*_service` does), and it is the line that makes the scoring rules testable without a database.

---

### Task 1: Merchant-string normalizer

**Files:**
- Modify: `backend/app/services/text_similarity.py`
- Test: `backend/tests/test_subscription_periodicity.py` (new file; holds both pure modules' tests)

**Interfaces:**
- Consumes: nothing.
- Produces: `merchant_key(raw: Optional[str]) -> str` — returns `""` when nothing usable survives. Callers must treat `""` as "cannot group this row".

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_subscription_periodicity.py`:

```python
"""The pure half of subscription detection: no session, no models.

Normalization is where this feature will actually fail, so the cases are
real bank-descriptor shapes rather than tidy invented ones.
"""
from app.services.text_similarity import merchant_key


def test_card_fragment_and_phone_fold_onto_one_key():
    assert merchant_key("NETFLIX.COM 4805*1234") == merchant_key("Netflix 866-579-7172")
    assert merchant_key("NETFLIX.COM 4805*1234") == "netflix"


def test_reference_code_is_dropped_but_a_digit_in_a_name_is_kept():
    assert merchant_key("SPOTIFY P2A3B4C5") == "spotify"
    # 7-ELEVEN keeps its digit-bearing token: one digit is a name, four is a ref.
    assert merchant_key("7-ELEVEN 33625") == merchant_key("7 ELEVEN #33625")


def test_noise_words_and_dates_are_dropped():
    assert merchant_key("POS DEBIT SPOTIFY USA 03/14") == "spotify usa"


def test_nothing_usable_returns_empty_string():
    assert merchant_key(None) == ""
    assert merchant_key("  4805 1234  ") == ""
```

- [ ] **Step 2: Run it and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_periodicity.py -q`
Expected: FAIL — `ImportError: cannot import name 'merchant_key' from 'app.services.text_similarity'`

- [ ] **Step 3: Implement**

Append to `backend/app/services/text_similarity.py` (and add `import re` next to the existing `from typing import Optional`):

```python
#: Fragments that are never part of a merchant's name. Order matters: the
#: phone pattern runs before the date pattern so "866-579-7172" is consumed
#: whole rather than half-eaten as a date.
_NOISE_PATTERNS = (
    re.compile(r"\b\d{3}[-\s]\d{3}[-\s]?\d{4}\b"),          # 866-579-7172
    re.compile(r"\b\d{1,2}[/-]\d{1,2}([/-]\d{2,4})?\b"),    # 03/14, 3-14-25
)
_TLD = re.compile(r"\.(com|net|org|co|io|br|uk)\b")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")
#: Words banks add to every descriptor. Dropping them is what lets one
#: merchant's card-present and card-not-present strings meet.
_NOISE_TOKENS = frozenset({
    "pos", "debit", "credit", "card", "payment", "pmt", "purchase",
    "recurring", "autopay", "ach", "web", "ppd", "des", "id", "visa",
    "mastercard", "www", "tst", "sq",
})


def merchant_key(raw: Optional[str]) -> str:
    """A stable grouping key for the merchant behind a bank descriptor.

    Not a display name and not reversible: two descriptors that mean the same
    shop must land on the same string, and that is the only promise. Empty
    means the descriptor carried no name at all, which the caller must treat
    as ungroupable rather than as a group of its own.
    """
    if not raw:
        return ""
    text = raw.lower()
    for pattern in _NOISE_PATTERNS:
        text = pattern.sub(" ", text)
    text = _NON_ALNUM.sub(" ", _TLD.sub(" ", text))

    tokens = []
    for token in text.split():
        if token in _NOISE_TOKENS:
            continue
        digits = sum(character.isdigit() for character in token)
        if digits == len(token):
            continue  # a store, card or order number
        if digits >= 2 and len(token) >= 5:
            continue  # a reference code: "p2a3b4c5", not a word
        tokens.append(token)
    return " ".join(tokens)
```

- [ ] **Step 4: Run it and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_periodicity.py -q`
Expected: PASS, 4 passed.

- [ ] **Step 5: Lint and commit**

```bash
cd backend && uv run --extra dev ruff check app/services/text_similarity.py tests/test_subscription_periodicity.py
git add backend/app/services/text_similarity.py backend/tests/test_subscription_periodicity.py
git commit -m "feat(subscriptions): fold bank descriptors onto one merchant key"
```

---

### Task 2: Periodicity classifier

**Files:**
- Create: `backend/app/services/subscription_periodicity.py`
- Test: `backend/tests/test_subscription_periodicity.py` (append)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `CADENCES: tuple[tuple[str, int, int], ...]` — `(name, target_days, tolerance_days)`.
  - `MIN_OCCURRENCES: int = 3`, `MAX_AMOUNT_VARIATION: float = 0.15`, `MIN_CADENCE_CONSISTENCY: float = 0.60`
  - `gaps(dates: Sequence[date]) -> list[int]`
  - `classify_cadence(day_gaps: Sequence[int]) -> tuple[Optional[str], float, int]` — `(cadence_or_None, consistency, median_gap)`. Returns a cadence only when consistency clears the threshold; the consistency and median are returned either way so a caller can log why it declined.
  - `amount_variation(amounts: Sequence[Decimal]) -> float` — coefficient of variation; `1.0` for empty input or a zero mean.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_subscription_periodicity.py`:

```python
from datetime import date
from decimal import Decimal

from app.services import subscription_periodicity as sp


def test_gaps_are_day_counts_between_sorted_dates():
    assert sp.gaps([date(2026, 3, 1), date(2026, 1, 1), date(2026, 2, 1)]) == [31, 28]


def test_clean_monthly_is_monthly_with_full_consistency():
    cadence, consistency, median = sp.classify_cadence([30, 31, 30, 31])
    assert (cadence, consistency, median) == ("monthly", 1.0, 30)


def test_weekend_drift_is_still_monthly():
    # Real billing lands early on weekends; 26..33 must not break the bucket.
    cadence, consistency, _ = sp.classify_cadence([30, 28, 33, 29, 31, 26])
    assert cadence == "monthly"
    assert consistency == 1.0


def test_weekly_and_yearly_buckets():
    assert sp.classify_cadence([7, 7, 8])[0] == "weekly"
    assert sp.classify_cadence([365, 366, 365])[0] == "yearly"


def test_irregular_shopping_is_not_a_cadence():
    # Median 11 falls inside biweekly's 14±3, so the median alone would say
    # yes. The consistency gate is what rejects it.
    cadence, consistency, _ = sp.classify_cadence([3, 11, 40, 2, 19])
    assert cadence is None
    assert consistency < sp.MIN_CADENCE_CONSISTENCY


def test_two_occurrences_is_never_enough():
    assert sp.classify_cadence([30]) == (None, 0.0, 0)


def test_amount_variation_separates_a_fixed_price_from_a_supermarket():
    assert sp.amount_variation([Decimal("39.90")] * 3) == 0.0
    assert sp.amount_variation([Decimal("10"), Decimal("100"), Decimal("50")]) > sp.MAX_AMOUNT_VARIATION
    assert sp.amount_variation([]) == 1.0
```

- [ ] **Step 2: Run it and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_periodicity.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.services.subscription_periodicity'`

- [ ] **Step 3: Implement**

Create `backend/app/services/subscription_periodicity.py`:

```python
"""Is this set of dates a series, and how often does it repeat?

Pure on purpose, the same way `reconciliation_engine` is: no session, no
models, no imports from anything that has them. The thresholds here are what
someone will actually tune after looking at their own data, and they are only
tunable if they can be exercised without a database.
"""
from __future__ import annotations

import statistics
from datetime import date
from decimal import Decimal
from typing import Optional, Sequence

#: (name, target days, tolerance). The names are exactly the six values
#: `RecurringTransaction.frequency` accepts, so a confirmed candidate needs
#: no translation on its way into a bill.
CADENCES: tuple[tuple[str, int, int], ...] = (
    ("weekly", 7, 2),
    ("biweekly", 14, 3),
    ("monthly", 30, 4),
    ("quarterly", 91, 10),
    ("semiannual", 182, 14),
    ("yearly", 365, 20),
)

MIN_OCCURRENCES = 3
MAX_AMOUNT_VARIATION = 0.15
MIN_CADENCE_CONSISTENCY = 0.60


def gaps(dates: Sequence[date]) -> list[int]:
    """Days between consecutive dates, ascending."""
    ordered = sorted(dates)
    return [(later - earlier).days for earlier, later in zip(ordered, ordered[1:])]


def classify_cadence(day_gaps: Sequence[int]) -> tuple[Optional[str], float, int]:
    """Which cadence these gaps are, how consistently, and their median gap.

    The median picks the bucket and the consistency decides whether to
    believe it. The median alone is not enough: irregular shopping has a
    median that lands inside some bucket by accident, and only the share of
    gaps that actually fall in the bucket separates that from real billing.

    A rejected classification still returns its consistency and median, so a
    caller can say *why* rather than only *no*.
    """
    if len(day_gaps) < MIN_OCCURRENCES - 1:
        return None, 0.0, 0
    median_gap = round(statistics.median(day_gaps))
    for name, target, tolerance in CADENCES:
        if abs(median_gap - target) <= tolerance:
            inside = sum(1 for gap in day_gaps if abs(gap - target) <= tolerance)
            consistency = inside / len(day_gaps)
            if consistency >= MIN_CADENCE_CONSISTENCY:
                return name, consistency, median_gap
            return None, consistency, median_gap
    return None, 0.0, median_gap


def amount_variation(amounts: Sequence[Decimal]) -> float:
    """Coefficient of variation: spread as a share of the mean.

    Scale-free, which is the point — 50 cents of drift on a 9.99 subscription
    is suspicious and on a 900.00 one is rounding. Returns 1.0 (reject) rather
    than raising when there is nothing to measure.
    """
    values = [float(amount) for amount in amounts]
    if not values:
        return 1.0
    mean = statistics.fmean(values)
    if mean == 0:
        return 1.0
    return statistics.pstdev(values) / abs(mean)
```

- [ ] **Step 4: Run it and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_periodicity.py -q`
Expected: PASS, 11 passed.

- [ ] **Step 5: Type-check and commit**

```bash
cd backend && uv run --extra dev ruff check app/services/subscription_periodicity.py tests/test_subscription_periodicity.py && uv run ty check app/services/subscription_periodicity.py
git add backend/app/services/subscription_periodicity.py backend/tests/test_subscription_periodicity.py
git commit -m "feat(subscriptions): classify a set of charge dates into a cadence"
```

---

### Task 3: Models, columns, and migration 090

**Files:**
- Create: `backend/app/models/subscription_candidate.py`, `backend/alembic/versions/090_subscription_candidates.py`
- Modify: `backend/app/models/recurring_transaction.py`, `backend/app/models/reconciliation.py:232-241`, `backend/app/models/__init__.py`
- Test: `backend/tests/test_subscription_detection.py` (new)

**Interfaces:**
- Consumes: nothing.
- Produces:
  - `SubscriptionCandidate` — `id, workspace_id, merchant_key, display_name, currency, account_id, cadence, median_interval_days, latest_amount, first_seen, last_seen, occurrence_count, scores, status, resolved_at, resolved_by, created_at`. Unique on `(workspace_id, merchant_key, currency)`. `status` in `pending|confirmed|declined`.
  - `SubscriptionCandidateTransaction` — composite PK `(candidate_id, transaction_id)`, both FKs CASCADE.
  - `RecurringTransaction.is_subscription: bool`, `.detected: bool`, `.include_in_forecast: bool` (default `True`), `.last_price_change_at: Optional[datetime]`, `.price_change_acknowledged_at: Optional[datetime]`, `.previous_amount: Optional[Decimal]`.
  - `reconciliation_events.action` accepts `'price_changed'`.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_subscription_detection.py`:

```python
"""Detection: the schema it needs, then the decisions it makes."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.models.recurring_transaction import RecurringTransaction
from app.models.subscription_candidate import (
    SubscriptionCandidate,
    SubscriptionCandidateTransaction,
)


async def test_existing_recurring_rows_default_to_todays_behaviour(
    session, test_user, test_workspace, test_account
):
    recurring = RecurringTransaction(
        user_id=test_user.id,
        workspace_id=test_workspace.id,
        account_id=test_account.id,
        description="Aluguel",
        amount=Decimal("1500.00"),
        currency="BRL",
        type="debit",
        frequency="monthly",
        start_date=date(2026, 1, 5),
        next_occurrence=date(2026, 2, 5),
    )
    session.add(recurring)
    await session.flush()

    assert recurring.is_subscription is False
    assert recurring.detected is False
    # The whole point of the default: forecasting keeps seeing every old row.
    assert recurring.include_in_forecast is True
    assert recurring.last_price_change_at is None
    assert recurring.price_change_acknowledged_at is None
    assert recurring.previous_amount is None


async def test_a_candidate_holds_its_member_charges(
    session, test_workspace, test_transactions
):
    candidate = SubscriptionCandidate(
        workspace_id=test_workspace.id,
        merchant_key="netflix",
        display_name="NETFLIX",
        currency="BRL",
        cadence="monthly",
        median_interval_days=30,
        latest_amount=Decimal("39.90"),
        first_seen=date(2026, 1, 1),
        last_seen=date(2026, 3, 1),
        occurrence_count=3,
        scores={"cadence_consistency": 1.0, "occurrence_count": 3, "amount_stability": 0.0},
    )
    session.add(candidate)
    await session.flush()

    assert candidate.status == "pending"
    session.add(
        SubscriptionCandidateTransaction(
            candidate_id=candidate.id, transaction_id=test_transactions[0].id
        )
    )
    await session.flush()

    members = await session.execute(
        select(SubscriptionCandidateTransaction).where(
            SubscriptionCandidateTransaction.candidate_id == candidate.id
        )
    )
    assert len(members.scalars().all()) == 1
```

- [ ] **Step 2: Run it and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_detection.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.models.subscription_candidate'`

- [ ] **Step 3: Create the models**

Create `backend/app/models/subscription_candidate.py`:

```python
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
    status: Mapped[str] = mapped_column(String(12), default="pending", server_default="pending")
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
```

- [ ] **Step 4: Register the models**

Read `backend/app/models/__init__.py` and add the new module alongside the existing imports, following whatever form is already there (a plain import, or a name added to `__all__`). If the file imports `from app.models.reconciliation import ...`, add:

```python
from app.models.subscription_candidate import (
    SubscriptionCandidate,
    SubscriptionCandidateTransaction,
)
```

and append `"SubscriptionCandidate"`, `"SubscriptionCandidateTransaction"` to `__all__` if one exists. This is what makes `Base.metadata.create_all` in `tests/conftest.py` build the tables.

- [ ] **Step 5: Add the six columns**

In `backend/app/models/recurring_transaction.py`, after the existing `auto_generate` column (keep it adjacent to the other behaviour flags, not at the end of the class):

```python
    #: A subscription, whether detected from history or hand-flagged. Gates
    #: the tolerance-aware match path in `recurring_match_service`: ordinary
    #: bills keep requiring an exact amount.
    is_subscription: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    #: Provenance only: it came from a detected candidate, not the form.
    detected: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default="false"
    )
    #: The bill-vs-watch choice. `is_active` already means paused/archived and
    #: `auto_generate` already means "materialize placeholders", so neither
    #: could carry this without overloading a load-bearing meaning.
    include_in_forecast: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default="true"
    )
    #: The badge is derived from these two rather than stored as a boolean, so
    #: it cannot drift out of step with the timestamps.
    last_price_change_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    price_change_acknowledged_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: What the price was before the last change, so the badge can read
    #: "was 10.99" without a query into the event stream per row.
    previous_amount: Mapped[Optional[Decimal]] = mapped_column(
        Numeric(precision=15, scale=2), nullable=True
    )
```

- [ ] **Step 6: Widen the event CHECK**

In `backend/app/models/reconciliation.py`, in `ReconciliationEvent.__table_args__`, replace the existing constraint with:

```python
        CheckConstraint(
            "action IN ('linked', 'suggested', 'accepted', 'declined',"
            " 'expired', 'unlinked', 'price_changed')",
            name="ck_reconciliation_event_action",
        ),
```

`price_changed` is 14 characters and fits the existing `String(16)`; `expectation_kind` has no CHECK, so `'recurring'` needs nothing.

- [ ] **Step 7: Run the model test**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_detection.py -q`
Expected: PASS, 2 passed.

- [ ] **Step 8: Write migration 090**

Create `backend/alembic/versions/090_subscription_candidates.py`:

```python
"""proposing a subscription instead of waiting to be told about one

Two tables and six columns, in one revision. The columns are meaningless
without the tables — a bill flagged `is_subscription` with nothing able to
propose one is a column nobody writes — so splitting them into 090 and 091
would only create an intermediate schema no version of the code targets.

Additive throughout. Every existing recurring row reads
`is_subscription = false`, `detected = false`, `include_in_forecast = true`,
which is precisely what it meant yesterday.
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "090"
down_revision = "089"
branch_labels = None
depends_on = None

_OLD_ACTIONS = (
    "action IN ('linked', 'suggested', 'accepted', 'declined',"
    " 'expired', 'unlinked')"
)
_NEW_ACTIONS = (
    "action IN ('linked', 'suggested', 'accepted', 'declined',"
    " 'expired', 'unlinked', 'price_changed')"
)


def upgrade() -> None:
    op.create_table(
        "subscription_candidates",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "workspace_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("workspaces.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("merchant_key", sa.String(200), nullable=False),
        sa.Column("display_name", sa.String(200), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column(
            "account_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("accounts.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("cadence", sa.String(16), nullable=False),
        sa.Column("median_interval_days", sa.Integer(), nullable=False),
        sa.Column("latest_amount", sa.Numeric(precision=15, scale=2), nullable=False),
        sa.Column("first_seen", sa.Date(), nullable=False),
        sa.Column("last_seen", sa.Date(), nullable=False),
        sa.Column("occurrence_count", sa.Integer(), nullable=False),
        sa.Column(
            "scores",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column(
            "status", sa.String(12), nullable=False, server_default="pending"
        ),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "resolved_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("users.id"),
            nullable=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'confirmed', 'declined')",
            name="ck_subscription_candidate_status",
        ),
        sa.UniqueConstraint(
            "workspace_id",
            "merchant_key",
            "currency",
            name="uq_subscription_candidate_merchant",
        ),
    )
    op.create_index(
        "ix_subscription_candidates_workspace_id",
        "subscription_candidates",
        ["workspace_id"],
    )
    op.create_index(
        "ix_subscription_candidates_queue",
        "subscription_candidates",
        ["workspace_id", "status"],
    )

    op.create_table(
        "subscription_candidate_transactions",
        sa.Column(
            "candidate_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("subscription_candidates.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "transaction_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("transactions.id", ondelete="CASCADE"),
            primary_key=True,
        ),
    )

    for name, column in (
        ("is_subscription", sa.Column("is_subscription", sa.Boolean(), nullable=False, server_default="false")),
        ("detected", sa.Column("detected", sa.Boolean(), nullable=False, server_default="false")),
        ("include_in_forecast", sa.Column("include_in_forecast", sa.Boolean(), nullable=False, server_default="true")),
        ("last_price_change_at", sa.Column("last_price_change_at", sa.DateTime(timezone=True), nullable=True)),
        ("price_change_acknowledged_at", sa.Column("price_change_acknowledged_at", sa.DateTime(timezone=True), nullable=True)),
        ("previous_amount", sa.Column("previous_amount", sa.Numeric(precision=15, scale=2), nullable=True)),
    ):
        op.add_column("recurring_transactions", column)

    op.drop_constraint(
        "ck_reconciliation_event_action", "reconciliation_events", type_="check"
    )
    op.create_check_constraint(
        "ck_reconciliation_event_action", "reconciliation_events", _NEW_ACTIONS
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_reconciliation_event_action", "reconciliation_events", type_="check"
    )
    op.create_check_constraint(
        "ck_reconciliation_event_action", "reconciliation_events", _OLD_ACTIONS
    )
    for name in (
        "previous_amount",
        "price_change_acknowledged_at",
        "last_price_change_at",
        "include_in_forecast",
        "detected",
        "is_subscription",
    ):
        op.drop_column("recurring_transactions", name)
    op.drop_table("subscription_candidate_transactions")
    op.drop_index("ix_subscription_candidates_queue", "subscription_candidates")
    op.drop_index("ix_subscription_candidates_workspace_id", "subscription_candidates")
    op.drop_table("subscription_candidates")
```

Note: the `for name, column in (...)` loop leaves `name` unused — ruff will flag it. Simplify to a plain tuple of columns and `op.add_column("recurring_transactions", column)` over it before committing.

- [ ] **Step 9: Verify the migration runs against the real database**

```bash
cd /Applications/MAMP/htdocs/tom/securo
docker compose exec -T backend alembic upgrade head
docker compose exec -T backend alembic downgrade -1
docker compose exec -T backend alembic upgrade head
```
Expected: three clean runs, no error. The down/up round trip is what catches a `downgrade()` that does not actually reverse.

- [ ] **Step 10: Full suite, then commit**

Run: `cd backend && uv run --extra dev pytest -q -x`
Expected: PASS — no existing test may break; the columns are all defaulted.

```bash
cd backend && uv run --extra dev ruff check . && uv run ty check .
git add backend/app/models backend/alembic/versions/090_subscription_candidates.py backend/tests/test_subscription_detection.py
git commit -m "feat(subscriptions): schema for candidates and price history"
```

---

### Task 4: Detection service

**Files:**
- Create: `backend/app/services/subscription_detection_service.py`
- Test: `backend/tests/test_subscription_detection.py` (append)

**Interfaces:**
- Consumes: `merchant_key` (Task 1), `subscription_periodicity` (Task 2), `SubscriptionCandidate`/`SubscriptionCandidateTransaction` (Task 3).
- Produces: `async def detect(session, workspace_id: uuid.UUID, *, lookback_months: int = 24, today: Optional[date] = None) -> dict[str, int]` returning `{"created": int, "updated": int, "skipped": int}`. `today` is injectable so tests are not date-dependent.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_subscription_detection.py`:

```python
from app.models.transaction import Transaction
from app.services import subscription_detection_service as detection


def _charge(workspace, account, description, amount, when, **kwargs):
    return Transaction(
        workspace_id=workspace.id,
        account_id=account.id,
        description=description,
        original_description=description,
        amount=Decimal(amount),
        currency="BRL",
        type="debit",
        status="posted",
        date=when,
        **kwargs,
    )


async def _monthly(session, workspace, account, description, amount, months=6):
    start = date(2026, 1, 5)
    rows = [
        _charge(
            workspace, account, description, amount,
            date(2026, 1 + offset, 5) if offset < 12 else start,
        )
        for offset in range(months)
    ]
    session.addall = None  # guard: use add_all, not a typo'd attribute
    session.add_all(rows)
    await session.flush()
    return rows


async def test_a_clean_monthly_series_becomes_one_pending_candidate(
    session, test_workspace, test_account
):
    await _monthly(session, test_workspace, test_account, "NETFLIX.COM 4805*1234", "39.90")

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 1
    candidate = (
        await session.execute(select(SubscriptionCandidate))
    ).scalar_one()
    assert candidate.cadence == "monthly"
    assert candidate.status == "pending"
    assert candidate.occurrence_count == 6
    assert candidate.latest_amount == Decimal("39.90")
    assert candidate.scores["cadence_consistency"] == 1.0
    members = (
        await session.execute(
            select(SubscriptionCandidateTransaction).where(
                SubscriptionCandidateTransaction.candidate_id == candidate.id
            )
        )
    ).scalars().all()
    assert len(members) == 6


async def test_a_supermarket_is_not_a_subscription(
    session, test_workspace, test_account
):
    # Same merchant, irregular dates, wildly different amounts: two gates fail.
    for offset, amount in ((0, "83.20"), (9, "210.00"), (13, "45.10"), (41, "312.75")):
        session.add(
            _charge(
                test_workspace, test_account, "SUPERMERCADO PAO DE ACUCAR",
                amount, date(2026, 1, 3) + timedelta(days=offset),
            )
        )
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0
    assert (await session.execute(select(SubscriptionCandidate))).first() is None


async def test_charges_already_linked_to_a_bill_are_invisible(
    session, test_user, test_workspace, test_account
):
    recurring = RecurringTransaction(
        user_id=test_user.id,
        workspace_id=test_workspace.id,
        account_id=test_account.id,
        description="Netflix",
        amount=Decimal("39.90"),
        currency="BRL",
        type="debit",
        frequency="monthly",
        start_date=date(2026, 1, 5),
        next_occurrence=date(2026, 7, 5),
    )
    session.add(recurring)
    await session.flush()
    rows = await _monthly(
        session, test_workspace, test_account, "NETFLIX.COM 4805*1234", "39.90"
    )
    for row in rows:
        row.recurring_transaction_id = recurring.id
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0


async def test_a_declined_candidate_is_never_offered_again(
    session, test_workspace, test_account
):
    await _monthly(session, test_workspace, test_account, "NETFLIX.COM 4805*1234", "39.90")
    await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))
    candidate = (await session.execute(select(SubscriptionCandidate))).scalar_one()
    candidate.status = "declined"
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0
    assert counts["skipped"] == 1
    refreshed = (await session.execute(select(SubscriptionCandidate))).scalar_one()
    assert refreshed.status == "declined"


async def test_rerunning_updates_the_same_candidate(
    session, test_workspace, test_account
):
    await _monthly(session, test_workspace, test_account, "NETFLIX.COM 4805*1234", "39.90")
    await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))
    session.add(
        _charge(test_workspace, test_account, "NETFLIX.COM 4805*1234", "44.90", date(2026, 7, 5))
    )
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 8, 1))

    assert counts == {"created": 0, "updated": 1, "skipped": 0}
    candidate = (await session.execute(select(SubscriptionCandidate))).scalar_one()
    assert candidate.occurrence_count == 7
    assert candidate.latest_amount == Decimal("44.90")


async def test_transfer_legs_are_excluded(session, test_workspace, test_account):
    pair = uuid.uuid4()
    rows = await _monthly(
        session, test_workspace, test_account, "TRANSFERENCIA POUPANCA", "500.00"
    )
    for row in rows:
        row.transfer_pair_id = pair
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0
```

Remove the `session.addall = None` guard line from `_monthly` — it was a note to the reader, not code. Use `session.add_all(rows)`.

- [ ] **Step 2: Run and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_detection.py -q`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.services.subscription_detection_service'`

- [ ] **Step 3: Implement**

Create `backend/app/services/subscription_detection_service.py`:

```python
"""Find the series a person never told us about.

Detection proposes; it never creates. A candidate is a question, and the
answer lives in `status`. That is the whole reason this is a table and not a
computed list: "no, and stop asking" has to be storable.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from typing import Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.recurring_transaction import RecurringTransaction
from app.models.subscription_candidate import (
    SubscriptionCandidate,
    SubscriptionCandidateTransaction,
)
from app.models.transaction import Transaction
from app.services import subscription_periodicity as periodicity
from app.services.text_similarity import merchant_key

#: 24 months: two full years, so a yearly subscription has a chance to show
#: three occurrences rather than two.
_LOOKBACK_MONTHS = 24


def _group_key(transaction: Transaction) -> str:
    """What makes two charges the same merchant.

    A payee is the person's own answer to that question and beats any string
    normalization, so it wins when set. `payee:` prefixes it so a payee id can
    never collide with a normalized descriptor.
    """
    if transaction.payee_id is not None:
        return f"payee:{transaction.payee_id}"
    return merchant_key(transaction.original_description or transaction.description)


async def detect(
    session: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    lookback_months: int = _LOOKBACK_MONTHS,
    today: Optional[date] = None,
) -> dict[str, int]:
    """Scan a workspace's history and upsert the candidates it implies."""
    today = today or date.today()
    cutoff = today - timedelta(days=lookback_months * 31)

    charges = (
        await session.execute(
            select(Transaction).where(
                Transaction.workspace_id == workspace_id,
                Transaction.status == "posted",
                Transaction.type == "debit",
                Transaction.transfer_pair_id.is_(None),
                # Already tracked, which also excludes generated placeholders
                # since those carry the bill's id.
                Transaction.recurring_transaction_id.is_(None),
                Transaction.date >= cutoff,
                Transaction.date <= today,
            )
        )
    ).scalars().all()

    groups: dict[tuple[str, str], list[Transaction]] = defaultdict(list)
    for charge in charges:
        key = _group_key(charge)
        if not key:
            continue  # a descriptor with no name in it: ungroupable
        groups[(key, charge.currency)].append(charge)

    tracked = await _tracked_merchant_keys(session, workspace_id)
    existing = {
        (row.merchant_key, row.currency): row
        for row in (
            await session.execute(
                select(SubscriptionCandidate).where(
                    SubscriptionCandidate.workspace_id == workspace_id
                )
            )
        ).scalars()
    }

    counts = {"created": 0, "updated": 0, "skipped": 0}
    for (key, currency), members in groups.items():
        current = existing.get((key, currency))
        # Answered means answered. A declined proposal is not re-offered and a
        # confirmed one is already a bill.
        if current is not None and current.status != "pending":
            counts["skipped"] += 1
            continue
        if key in tracked:
            counts["skipped"] += 1
            continue

        proposal = _score(members)
        if proposal is None:
            continue

        if current is None:
            current = SubscriptionCandidate(
                workspace_id=workspace_id, merchant_key=key, currency=currency
            )
            session.add(current)
            counts["created"] += 1
        else:
            counts["updated"] += 1

        for field, value in proposal.items():
            setattr(current, field, value)
        await session.flush()
        await _replace_members(session, current, members)

    return counts


def _score(members: list[Transaction]) -> Optional[dict[str, object]]:
    """The candidate this group justifies, or None if it justifies none."""
    if len(members) < periodicity.MIN_OCCURRENCES:
        return None
    ordered = sorted(members, key=lambda row: row.date)
    day_gaps = periodicity.gaps([row.date for row in ordered])
    cadence, consistency, median_gap = periodicity.classify_cadence(day_gaps)
    if cadence is None:
        return None
    variation = periodicity.amount_variation([row.amount for row in ordered])
    if variation > periodicity.MAX_AMOUNT_VARIATION:
        return None

    latest = ordered[-1]
    return {
        "display_name": (latest.original_description or latest.description or "")[:200],
        "account_id": latest.account_id,
        "cadence": cadence,
        "median_interval_days": median_gap,
        "latest_amount": Decimal(latest.amount),
        "first_seen": ordered[0].date,
        "last_seen": latest.date,
        "occurrence_count": len(ordered),
        "scores": {
            "cadence_consistency": round(consistency, 3),
            "occurrence_count": len(ordered),
            "amount_stability": round(1.0 - variation, 3),
        },
        "status": "pending",
    }


async def _tracked_merchant_keys(
    session: AsyncSession, workspace_id: uuid.UUID
) -> set[str]:
    """Merchants that already have an active bill, so they are not re-offered."""
    rows = (
        await session.execute(
            select(RecurringTransaction.description).where(
                RecurringTransaction.workspace_id == workspace_id,
                RecurringTransaction.is_active.is_(True),
            )
        )
    ).scalars()
    return {key for key in (merchant_key(row) for row in rows) if key}


async def _replace_members(
    session: AsyncSession,
    candidate: SubscriptionCandidate,
    members: list[Transaction],
) -> None:
    """Rewrite the membership rather than diff it.

    A group of a dozen rows is small and the write happens once per scan, so
    delete-and-insert is cheaper to read than a diff and cannot leave a stale
    member behind.
    """
    from sqlalchemy import delete

    await session.execute(
        delete(SubscriptionCandidateTransaction).where(
            SubscriptionCandidateTransaction.candidate_id == candidate.id
        )
    )
    session.add_all(
        SubscriptionCandidateTransaction(
            candidate_id=candidate.id, transaction_id=member.id
        )
        for member in members
    )
    await session.flush()
```

- [ ] **Step 4: Run and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_detection.py -q`
Expected: PASS, 8 passed. If `test_a_declined_candidate_is_never_offered_again` reports `skipped == 0`, the `status != "pending"` branch is being reached before the group is built — check `_group_key` returns the same key on the second run.

- [ ] **Step 5: Commit**

```bash
cd backend && uv run --extra dev ruff check app/services/subscription_detection_service.py tests/test_subscription_detection.py && uv run ty check app/services/subscription_detection_service.py
git add backend/app/services/subscription_detection_service.py backend/tests/test_subscription_detection.py
git commit -m "feat(subscriptions): propose subscriptions found in transaction history"
```

---

### Task 5: Detect and list endpoints

**Files:**
- Create: `backend/app/schemas/subscription_candidate.py`, `backend/tests/test_subscription_api.py`
- Modify: `backend/app/api/recurring_transactions.py`

**Interfaces:**
- Consumes: `detection.detect` (Task 4).
- Produces:
  - `SubscriptionCandidateRead` (Pydantic, `from_attributes=True`)
  - `DetectionSummary` — `{created, updated, skipped}`
  - `POST /api/recurring-transactions/detect` → `DetectionSummary`
  - `GET /api/recurring-transactions/candidates` → `list[SubscriptionCandidateRead]`, pending only, newest `last_seen` first.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_subscription_api.py`:

```python
"""The candidate queue over HTTP, including who is allowed to answer it."""
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models.subscription_candidate import SubscriptionCandidate
from app.models.transaction import Transaction


async def _seed_monthly(session, workspace, account, description="NETFLIX.COM 4805*1234"):
    session.add_all(
        Transaction(
            workspace_id=workspace.id,
            account_id=account.id,
            description=description,
            original_description=description,
            amount=Decimal("39.90"),
            currency="BRL",
            type="debit",
            status="posted",
            date=date(2026, 1 + offset, 5),
        )
        for offset in range(6)
    )
    await session.commit()


async def test_detect_then_list_returns_the_pending_candidate(
    client, session, auth_headers, test_workspace, test_account
):
    await _seed_monthly(session, test_workspace, test_account)

    detected = await client.post(
        "/api/recurring-transactions/detect", headers=auth_headers
    )
    assert detected.status_code == 200
    assert detected.json()["created"] == 1

    listed = await client.get(
        "/api/recurring-transactions/candidates", headers=auth_headers
    )
    assert listed.status_code == 200
    body = listed.json()
    assert len(body) == 1
    assert body[0]["cadence"] == "monthly"
    assert body[0]["occurrence_count"] == 6
    assert body[0]["latest_amount"] == "39.90"
    assert body[0]["scores"]["cadence_consistency"] == 1.0


async def test_a_viewer_may_read_the_queue_but_not_run_detection(
    client, session, viewer_auth_headers, test_workspace, test_account
):
    await _seed_monthly(session, test_workspace, test_account)

    assert (
        await client.get(
            "/api/recurring-transactions/candidates", headers=viewer_auth_headers
        )
    ).status_code == 200
    assert (
        await client.post(
            "/api/recurring-transactions/detect", headers=viewer_auth_headers
        )
    ).status_code == 403


async def test_confirmed_and_declined_candidates_are_not_listed(
    client, session, auth_headers, test_workspace
):
    session.add_all(
        SubscriptionCandidate(
            workspace_id=test_workspace.id,
            merchant_key=key,
            display_name=key,
            currency="BRL",
            cadence="monthly",
            median_interval_days=30,
            latest_amount=Decimal("10.00"),
            first_seen=date(2026, 1, 1),
            last_seen=date(2026, 3, 1),
            occurrence_count=3,
            status=status,
        )
        for key, status in (("a", "confirmed"), ("b", "declined"), ("c", "pending"))
    )
    await session.commit()

    body = (
        await client.get(
            "/api/recurring-transactions/candidates", headers=auth_headers
        )
    ).json()
    assert [row["merchant_key"] for row in body] == ["c"]
```

- [ ] **Step 2: Run and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_api.py -q`
Expected: FAIL — 404 on both routes.

- [ ] **Step 3: Write the schemas**

Create `backend/app/schemas/subscription_candidate.py`:

```python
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
```

- [ ] **Step 4: Add the two routes**

In `backend/app/api/recurring_transactions.py`, add to the imports:

```python
from app.models.subscription_candidate import SubscriptionCandidate
from app.schemas.subscription_candidate import (
    DetectionSummary,
    SubscriptionCandidateRead,
    SubscriptionConfirm,
)
from app.services import subscription_detection_service as detection
```

and append the routes (matching the dependency style already in the file — `ctx.workspace.id`, `ctx.user_id`):

```python
@router.post("/detect", response_model=DetectionSummary)
async def detect_subscriptions(
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Scan history and refresh this workspace's candidate queue.

    A write, not a read: it upserts rows. So it takes the writable dependency,
    which is also what keeps a viewer from triggering a full-history scan.
    """
    counts = await detection.detect(session, ctx.workspace.id)
    await session.commit()
    return DetectionSummary(**counts)


@router.get("/candidates", response_model=list[SubscriptionCandidateRead])
async def list_subscription_candidates(
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Unanswered proposals, most recently seen first."""
    result = await session.execute(
        select(SubscriptionCandidate)
        .where(
            SubscriptionCandidate.workspace_id == ctx.workspace.id,
            SubscriptionCandidate.status == "pending",
        )
        .order_by(SubscriptionCandidate.last_seen.desc())
    )
    return result.scalars().all()
```

Route order matters: these are literal paths and must be declared **before** any `@router.get("/{recurring_id}")` in the file, or FastAPI will try to parse `"candidates"` as a UUID. Read the file and place them above the parameterized routes.

- [ ] **Step 5: Run and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_api.py -q`
Expected: PASS, 3 passed.

- [ ] **Step 6: Commit**

```bash
cd backend && uv run --extra dev ruff check . && uv run ty check .
git add backend/app/schemas/subscription_candidate.py backend/app/api/recurring_transactions.py backend/tests/test_subscription_api.py
git commit -m "feat(subscriptions): expose the candidate queue"
```

---

### Task 6: Confirm and decline

**Files:**
- Modify: `backend/app/api/recurring_transactions.py`, `backend/app/services/subscription_detection_service.py`
- Test: `backend/tests/test_subscription_api.py` (append)

**Interfaces:**
- Consumes: `SubscriptionConfirm` (Task 5), the six new columns (Task 3).
- Produces:
  - `async def confirm(session, candidate: SubscriptionCandidate, *, user_id: uuid.UUID, mode: str, category_id: Optional[uuid.UUID]) -> RecurringTransaction` in `subscription_detection_service`.
  - `POST /api/recurring-transactions/candidates/{candidate_id}/confirm` → `RecurringTransactionResponse`
  - `POST /api/recurring-transactions/candidates/{candidate_id}/decline` → `204`

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_subscription_api.py`:

```python
from app.models.recurring_transaction import RecurringTransaction
from app.models.subscription_candidate import SubscriptionCandidateTransaction


async def _detect_one(client, auth_headers, session, workspace, account):
    await _seed_monthly(session, workspace, account)
    await client.post("/api/recurring-transactions/detect", headers=auth_headers)
    return (
        await session.execute(select(SubscriptionCandidate))
    ).scalar_one()


async def test_confirming_as_a_bill_creates_a_forecast_joining_subscription(
    client, session, auth_headers, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_workspace, test_account
    )

    response = await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/confirm",
        headers=auth_headers,
        json={"mode": "bill"},
    )
    assert response.status_code == 201

    recurring = (
        await session.execute(select(RecurringTransaction))
    ).scalar_one()
    assert recurring.is_subscription is True
    assert recurring.detected is True
    assert recurring.include_in_forecast is True
    assert recurring.frequency == "monthly"
    assert recurring.amount == Decimal("39.90")
    # The bank sends the real charge; generating a placeholder too would
    # double-count it.
    assert recurring.auto_generate is False
    assert recurring.next_occurrence > candidate.last_seen

    # The charges that justified the proposal now point at the bill, so a
    # second detection run cannot re-offer them.
    linked = (
        await session.execute(
            select(Transaction).where(
                Transaction.recurring_transaction_id == recurring.id
            )
        )
    ).scalars().all()
    assert len(linked) == 6


async def test_confirming_as_watch_stays_out_of_the_forecast(
    client, session, auth_headers, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_workspace, test_account
    )

    await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/confirm",
        headers=auth_headers,
        json={"mode": "watch"},
    )

    recurring = (await session.execute(select(RecurringTransaction))).scalar_one()
    assert recurring.is_subscription is True
    assert recurring.include_in_forecast is False


async def test_declining_is_permanent_and_removes_it_from_the_queue(
    client, session, auth_headers, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_workspace, test_account
    )

    declined = await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/decline",
        headers=auth_headers,
    )
    assert declined.status_code == 204

    assert (
        await client.get(
            "/api/recurring-transactions/candidates", headers=auth_headers
        )
    ).json() == []
    # And a fresh scan does not bring it back.
    again = await client.post(
        "/api/recurring-transactions/detect", headers=auth_headers
    )
    assert again.json()["created"] == 0


async def test_a_viewer_cannot_answer_a_candidate(
    client, session, auth_headers, viewer_auth_headers, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_workspace, test_account
    )

    for suffix in ("confirm", "decline"):
        response = await client.post(
            f"/api/recurring-transactions/candidates/{candidate.id}/{suffix}",
            headers=viewer_auth_headers,
            json={"mode": "bill"},
        )
        assert response.status_code == 403


async def test_answering_a_candidate_twice_is_a_conflict(
    client, session, auth_headers, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_workspace, test_account
    )
    await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/decline",
        headers=auth_headers,
    )

    second = await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/confirm",
        headers=auth_headers,
        json={"mode": "bill"},
    )
    assert second.status_code == 409


async def test_confirming_an_unknown_candidate_is_404(client, auth_headers):
    import uuid as _uuid

    response = await client.post(
        f"/api/recurring-transactions/candidates/{_uuid.uuid4()}/confirm",
        headers=auth_headers,
        json={"mode": "bill"},
    )
    assert response.status_code == 404
```

- [ ] **Step 2: Run and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_api.py -q -k confirm or decline`
Expected: FAIL — 404 on the confirm/decline routes.

- [ ] **Step 3: Add the confirm service function**

Append to `backend/app/services/subscription_detection_service.py`:

```python
async def confirm(
    session: AsyncSession,
    candidate: SubscriptionCandidate,
    *,
    user_id: uuid.UUID,
    mode: str,
    category_id: Optional[uuid.UUID] = None,
) -> RecurringTransaction:
    """Turn an accepted proposal into an ordinary bill.

    Ordinary is the point: from here on, forecasting, the Recurring page and
    charge matching all treat it as any other row, and the only things that
    remember it was detected are two provenance columns.

    `auto_generate` is False because a subscription's real charge arrives from
    the bank. Materializing a placeholder as well would show the person the
    same payment twice until matching caught up.
    """
    from app.services.recurring_transaction_service import _advance_date

    intended_day = candidate.last_seen.day
    recurring = RecurringTransaction(
        user_id=user_id,
        workspace_id=candidate.workspace_id,
        account_id=candidate.account_id,
        category_id=category_id,
        description=candidate.display_name,
        amount=candidate.latest_amount,
        currency=candidate.currency,
        type="debit",
        frequency=candidate.cadence,
        day_of_month=intended_day,
        start_date=candidate.first_seen,
        next_occurrence=_advance_date(
            candidate.last_seen, candidate.cadence, intended_day=intended_day
        ),
        is_active=True,
        auto_generate=False,
        is_subscription=True,
        detected=True,
        include_in_forecast=mode == "bill",
    )
    session.add(recurring)
    await session.flush()

    member_ids = (
        await session.execute(
            select(SubscriptionCandidateTransaction.transaction_id).where(
                SubscriptionCandidateTransaction.candidate_id == candidate.id
            )
        )
    ).scalars().all()
    if member_ids:
        await session.execute(
            update(Transaction)
            .where(Transaction.id.in_(member_ids))
            .values(recurring_transaction_id=recurring.id)
        )

    candidate.status = "confirmed"
    candidate.resolved_at = datetime.now(timezone.utc)
    candidate.resolved_by = user_id
    await session.flush()
    return recurring
```

Add to that module's imports: `from datetime import date, datetime, timedelta, timezone` and `from sqlalchemy import delete, select, update` (hoisting the `delete` that `_replace_members` currently imports inline).

- [ ] **Step 4: Add the two routes**

In `backend/app/api/recurring_transactions.py`, above the parameterized routes:

```python
async def _pending_candidate(
    session: AsyncSession, workspace_id: uuid.UUID, candidate_id: uuid.UUID
) -> SubscriptionCandidate:
    """The candidate, if it is this workspace's and still unanswered.

    404 for someone else's row and 409 for an answered one: not knowing it
    exists and knowing the question is already settled are different facts,
    and only the second is safe to tell.
    """
    candidate = (
        await session.execute(
            select(SubscriptionCandidate).where(
                SubscriptionCandidate.id == candidate_id,
                SubscriptionCandidate.workspace_id == workspace_id,
            )
        )
    ).scalar_one_or_none()
    if candidate is None:
        raise HTTPException(status_code=404, detail="Subscription candidate not found")
    if candidate.status != "pending":
        raise HTTPException(
            status_code=409, detail="Subscription candidate already answered"
        )
    return candidate


@router.post(
    "/candidates/{candidate_id}/confirm",
    response_model=RecurringTransactionResponse,
    status_code=201,
)
async def confirm_subscription_candidate(
    candidate_id: uuid.UUID,
    payload: SubscriptionConfirm,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    candidate = await _pending_candidate(session, ctx.workspace.id, candidate_id)
    # One savepoint: a bill created without its charges backfilled would be
    # re-proposed on the next scan, and the person would see the same
    # subscription twice.
    async with session.begin_nested():
        recurring = await detection.confirm(
            session,
            candidate,
            user_id=ctx.user_id,
            mode=payload.mode,
            category_id=payload.category_id,
        )
    await session.commit()
    return recurring


@router.post("/candidates/{candidate_id}/decline", status_code=204)
async def decline_subscription_candidate(
    candidate_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Permanent, by design: `detect` skips any candidate that is not pending."""
    candidate = await _pending_candidate(session, ctx.workspace.id, candidate_id)
    candidate.status = "declined"
    candidate.resolved_at = datetime.now(timezone.utc)
    candidate.resolved_by = ctx.user_id
    await session.commit()
```

Add whatever of `uuid`, `HTTPException`, `select`, and `datetime`/`timezone` the file does not already import. `RecurringTransactionResponse` is the response model the file's existing routes use — reuse that exact name; do not invent a second one.

- [ ] **Step 5: Run and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_api.py -q`
Expected: PASS, 9 passed.

If `test_confirming_as_a_bill...` fails on the `uq_recurring_tx` unique constraint (`user_id, description, frequency, start_date`), the workspace already has a hand-made bill with that exact descriptor. Catch `IntegrityError` around the savepoint and raise `HTTPException(status_code=409, detail="A recurring transaction with this description already exists")`, then add a test for it.

- [ ] **Step 6: Commit**

```bash
cd backend && uv run --extra dev ruff check . && uv run ty check . && uv run --extra dev pytest -q
git add backend/app/api/recurring_transactions.py backend/app/services/subscription_detection_service.py backend/tests/test_subscription_api.py
git commit -m "feat(subscriptions): confirm a candidate as a bill or a watch"
```

---

### Task 7: `include_in_forecast` filters projections

**Files:**
- Modify: `backend/app/services/dashboard_service.py` (~line 92), `backend/app/services/transaction_calendar_service.py` (~line 454)
- Test: `backend/tests/test_subscription_detection.py` (append)

**Interfaces:**
- Consumes: `RecurringTransaction.include_in_forecast` (Task 3).
- Produces: nothing new; the two forecast queries gain one predicate each.

- [ ] **Step 1: Locate both queries**

Run: `cd backend && grep -rn "RecurringTransaction.is_active" app/services/dashboard_service.py app/services/transaction_calendar_service.py`

Expected: one hit in each file. These are the two places the RFC names as where forecasting reads recurring rows. If either file has more than one hit, add the predicate to every query that produces *projections* and to none that produces a management list — a "watch only" subscription must still appear on the Recurring page.

- [ ] **Step 2: Write the failing test**

Append to `backend/tests/test_subscription_detection.py`:

```python
from app.services import transaction_calendar_service


async def test_a_watch_only_subscription_is_not_projected(
    session, test_user, test_workspace, test_account
):
    shared = dict(
        user_id=test_user.id,
        workspace_id=test_workspace.id,
        account_id=test_account.id,
        amount=Decimal("39.90"),
        currency="BRL",
        type="debit",
        frequency="monthly",
        start_date=date(2026, 1, 5),
        next_occurrence=date(2026, 6, 5),
        auto_generate=False,
        is_subscription=True,
    )
    session.add_all(
        [
            RecurringTransaction(description="Netflix bill", include_in_forecast=True, **shared),
            RecurringTransaction(description="Netflix watch", include_in_forecast=False, **shared),
        ]
    )
    await session.flush()

    projected = await transaction_calendar_service.get_month(
        session,
        workspace_id=test_workspace.id,
        user_id=test_user.id,
        year=2026,
        month=6,
    )

    descriptions = str(projected)
    assert "Netflix bill" in descriptions
    assert "Netflix watch" not in descriptions
```

Read `transaction_calendar_service` first and replace `get_month(...)` with the real public entry point and its real signature — the assertion shape (one included, one excluded) is what matters, not the call. If the calendar service's entry point is awkward to call directly, assert against `dashboard_service`'s upcoming-bills function instead and keep the same two-row setup.

- [ ] **Step 3: Run and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_detection.py -q -k watch_only`
Expected: FAIL — both descriptions present.

- [ ] **Step 4: Add the predicate**

In each of the two queries found in Step 1, next to the existing `is_active` filter:

```python
            RecurringTransaction.include_in_forecast.is_(True),
```

- [ ] **Step 5: Run and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_detection.py tests/test_dashboard.py -q`
Expected: PASS. Every existing dashboard and calendar test must still pass — the column defaults to `True`, so no existing row changes behaviour. If any fail, a query that is not a projection was modified; revert that one.

- [ ] **Step 6: Commit**

```bash
cd backend && uv run --extra dev pytest -q
git add backend/app/services/dashboard_service.py backend/app/services/transaction_calendar_service.py backend/tests/test_subscription_detection.py
git commit -m "feat(subscriptions): keep watch-only subscriptions out of projections"
```

---

### Task 8: Price-change matching

**Files:**
- Modify: `backend/app/services/recurring_match_service.py`, `backend/app/services/connection_service.py` (~2058), `backend/app/services/import_service.py` (~914)
- Test: `backend/tests/test_subscription_price_change.py` (new)

**Interfaces:**
- Consumes: `RecurringTransaction.is_subscription`, `.previous_amount`, `.last_price_change_at` (Task 3).
- Produces:
  - `find_bill_for_incoming(...)` — unchanged signature; now falls back to a ±25% match when the exact query finds nothing **and** the bill is a subscription.
  - `async def apply_price_change(session, recurring: RecurringTransaction, new_amount: Decimal, *, transaction_id: Optional[uuid.UUID] = None) -> bool` — returns `True` when it changed something. A no-op for non-subscriptions and for equal amounts, so callers may call it unconditionally.

- [ ] **Step 1: Write the failing test**

Create `backend/tests/test_subscription_price_change.py`:

```python
"""A subscription whose price moved must still match its bill.

The regression guard here is the important test: relaxing the amount compare
for subscriptions must not relax it for the rent.
"""
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models.reconciliation import ReconciliationEvent
from app.models.recurring_transaction import RecurringTransaction
from app.services import recurring_match_service as rms


def _bill(test_user, test_workspace, test_account, **overrides):
    fields = dict(
        user_id=test_user.id,
        workspace_id=test_workspace.id,
        account_id=test_account.id,
        description="Netflix",
        amount=Decimal("39.90"),
        currency="BRL",
        type="debit",
        frequency="monthly",
        start_date=date(2026, 1, 5),
        next_occurrence=date(2026, 6, 5),
        auto_generate=False,
    )
    fields.update(overrides)
    return RecurringTransaction(**fields)


async def test_a_subscription_matches_a_charge_that_went_up(
    session, test_user, test_workspace, test_account
):
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.flush()

    match = await rms.find_bill_for_incoming(
        session, test_user.id, test_account.id,
        Decimal("44.90"), "BRL", "debit", date(2026, 6, 5), "NETFLIX.COM",
    )

    assert match is not None and match.id == bill.id


async def test_applying_the_change_updates_the_bill_and_writes_history(
    session, test_user, test_workspace, test_account
):
    bill = _bill(
        test_user, test_workspace, test_account,
        is_subscription=True, amount_primary=Decimal("39.90"),
    )
    session.add(bill)
    await session.flush()

    changed = await rms.apply_price_change(session, bill, Decimal("44.90"))
    await session.flush()

    assert changed is True
    assert bill.amount == Decimal("44.90")
    assert bill.previous_amount == Decimal("39.90")
    assert bill.amount_primary == Decimal("44.90")
    assert bill.last_price_change_at is not None
    assert bill.price_change_acknowledged_at is None  # the badge is now showing

    event = (await session.execute(select(ReconciliationEvent))).scalar_one()
    assert event.action == "price_changed"
    assert event.expectation_kind == "recurring"
    assert event.expectation_id == bill.id
    assert event.detail["from"] == "39.90"
    assert event.detail["to"] == "44.90"
    assert event.user_id is None  # the system did this on its own


async def test_applying_no_change_writes_nothing(
    session, test_user, test_workspace, test_account
):
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.flush()

    assert await rms.apply_price_change(session, bill, Decimal("39.90")) is False
    assert (await session.execute(select(ReconciliationEvent))).first() is None


async def test_a_jump_beyond_the_tolerance_is_not_absorbed_as_a_price_change(
    session, test_user, test_workspace, test_account
):
    # 39.90 -> 400.00 from the same merchant is not a price rise, and calling
    # it one would silently rewrite the forecast. It stays unmatched and
    # reaches the person as a fresh detection candidate instead.
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.flush()

    match = await rms.find_bill_for_incoming(
        session, test_user.id, test_account.id,
        Decimal("400.00"), "BRL", "debit", date(2026, 6, 5), "NETFLIX.COM",
    )

    assert match is None
    assert bill.amount == Decimal("39.90")


async def test_an_ordinary_bill_still_requires_an_exact_amount(
    session, test_user, test_workspace, test_account
):
    # The regression guard. `is_subscription` defaults False, so the rent
    # behaves exactly as it did before this feature existed.
    bill = _bill(
        test_user, test_workspace, test_account,
        description="Aluguel", amount=Decimal("1500.00"),
    )
    session.add(bill)
    await session.flush()

    assert (
        await rms.find_bill_for_incoming(
            session, test_user.id, test_account.id,
            Decimal("1550.00"), "BRL", "debit", date(2026, 6, 5), "ALUGUEL",
        )
    ) is None
    assert (
        await rms.find_bill_for_incoming(
            session, test_user.id, test_account.id,
            Decimal("1500.00"), "BRL", "debit", date(2026, 6, 5), "ALUGUEL",
        )
    ) is not None
```

- [ ] **Step 2: Run and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_price_change.py -q`
Expected: FAIL — `AttributeError: module ... has no attribute 'apply_price_change'`, and the ±25% test returns `None`.

- [ ] **Step 3: Add the fallback and the writer**

In `backend/app/services/recurring_match_service.py`, add to the imports:

```python
from dataclasses import replace
from datetime import datetime, timezone

from app.models.reconciliation import ReconciliationEvent
```

Add the constant near the module's other tuning values:

```python
#: How far a subscription's price may move and still be the same
#: subscription. Above this it is not a price change but a different charge,
#: and pretending otherwise would silently rewrite the forecast.
_PRICE_CHANGE_TOLERANCE = Decimal("0.25")
```

Change the last line of `find_bill_for_incoming` from `return best` to:

```python
    if best is None:
        return await _find_subscription_allowing_price_change(
            session, user_id, account_id, amount, currency, tx_type, tx_date, description
        )
    return best
```

Then add, directly below `find_bill_for_incoming`:

```python
async def _find_subscription_allowing_price_change(
    session: AsyncSession,
    user_id: uuid.UUID,
    account_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    tx_type: str,
    tx_date: date,
    description: Optional[str],
) -> Optional[RecurringTransaction]:
    """The same search, for subscriptions, with the amount gate widened.

    Every other gate is the one `find_bill_for_incoming` applies — account,
    currency, type, date window, description scoring. The tolerance is
    enforced in SQL, and the engine is then handed an expectation whose
    amount is the charge's, so `evaluate` scores the date and the description
    and is not asked to have an opinion about an amount already checked.

    That is deliberately not a change to `evaluate`: relaxing the compare
    inside the engine would relax it for invoices and placeholders too.
    """
    from app.services.recurring_transaction_service import adjust_weekend_date

    result = await session.execute(
        select(RecurringTransaction).where(
            RecurringTransaction.user_id == user_id,
            RecurringTransaction.account_id == account_id,
            RecurringTransaction.is_active.is_(True),
            RecurringTransaction.is_subscription.is_(True),
            # Exact matches were the caller's job and already failed.
            RecurringTransaction.amount != amount,
            RecurringTransaction.amount >= amount * (1 - _PRICE_CHANGE_TOLERANCE),
            RecurringTransaction.amount <= amount * (1 + _PRICE_CHANGE_TOLERANCE),
            RecurringTransaction.currency == currency,
            RecurringTransaction.type == tx_type,
        )
    )
    charge = Movement(
        amount=amount,
        currency=currency,
        direction=tx_type,
        when=tx_date,
        description=description,
        account_id=account_id,
    )

    best: Optional[RecurringTransaction] = None
    best_score = -1.0
    composed: Optional[dict] = None
    for recurring in result.scalars():
        if composed is None:
            composed = await reconciliation_rule_service.resolve(
                session,
                recurring.workspace_id,
                reconciliation_policy.MATCH_RECURRING["node"],
            )
        occurrence = adjust_weekend_date(
            recurring.next_occurrence, recurring.weekend_adjustment
        )
        decision = evaluate(
            charge,
            [replace(_as_occurrence(recurring, occurrence), amount=amount)],
            reconciliation_rule_service.narrow_for_frequency(
                composed, recurring.frequency
            ),
        )
        if decision.port == "linked" and decision.score > best_score:
            best_score = decision.score
            best = recurring
    return best


async def apply_price_change(
    session: AsyncSession,
    recurring: RecurringTransaction,
    new_amount: Decimal,
    *,
    transaction_id: Optional[uuid.UUID] = None,
) -> bool:
    """Record that a subscription's price moved, and move the bill with it.

    Safe to call for every match: a non-subscription or an unchanged amount
    returns False having written nothing, so the sync path needs one
    unconditional call rather than a condition repeated at each call site.

    The stored amount is updated, not merely flagged, because the forecast
    reads it. A person who is told the price changed but still sees next
    month projected at the old price has been told nothing useful.
    """
    old_amount = Decimal(recurring.amount or 0)
    if not recurring.is_subscription or old_amount == new_amount:
        return False

    if recurring.amount_primary is not None and old_amount != 0:
        # Keep the primary-currency figure proportional rather than
        # re-deriving it: the rate that produced it is the rate that was
        # right on the day, and this is the same money at a new price.
        recurring.amount_primary = (
            Decimal(recurring.amount_primary) / old_amount
        ) * new_amount
    recurring.previous_amount = old_amount
    recurring.amount = new_amount
    recurring.last_price_change_at = datetime.now(timezone.utc)

    session.add(
        ReconciliationEvent(
            workspace_id=recurring.workspace_id,
            action="price_changed",
            transaction_id=transaction_id,
            expectation_kind="recurring",
            expectation_id=recurring.id,
            amount=new_amount,
            # Null user: the rules did this, nobody asked for it.
            user_id=None,
            detail={
                "from": str(old_amount),
                "to": str(new_amount),
                "currency": recurring.currency,
            },
        )
    )
    return True
```

- [ ] **Step 4: Run and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_price_change.py tests/test_recurring_match.py -q`
Expected: PASS — the new file plus all existing `test_recurring_match.py` tests. Those existing tests are the real regression signal for this task; if any of them fails, the fallback is firing for non-subscriptions.

- [ ] **Step 5: Wire the two sync call sites**

Both callers already sit beside `advance_past`. In `backend/app/services/connection_service.py`, in the block at ~line 2058:

```python
                if recurring_link is not None:
                    await recurring_match_service.apply_price_change(
                        session,
                        recurring_link,
                        txn_data.amount,
                        transaction_id=transaction.id,
                    )
                    recurring_match_service.advance_past(
                        recurring_link, txn_data.date
                    )
```

And in `backend/app/services/import_service.py` at ~line 914:

```python
        if recurring_link is not None:
            await recurring_match_service.apply_price_change(
                session, recurring_link, txn_data.amount, transaction_id=incoming.id
            )
            recurring_match_service.advance_past(recurring_link, txn_data.date)
```

Both already run after `await session.flush()`, so the transaction id exists.

- [ ] **Step 6: Run the sync and import suites**

Run: `cd backend && uv run --extra dev pytest tests/test_import_service.py tests/test_connection_service.py -q`
Expected: PASS. (If those filenames differ, find them: `ls tests | grep -E "import|connection"`.)

- [ ] **Step 7: Commit**

```bash
cd backend && uv run --extra dev ruff check . && uv run ty check . && uv run --extra dev pytest -q
git add backend/app/services/recurring_match_service.py backend/app/services/connection_service.py backend/app/services/import_service.py backend/tests/test_subscription_price_change.py
git commit -m "feat(subscriptions): match a subscription whose price changed"
```

---

### Task 9: Acknowledge a price change

**Files:**
- Modify: `backend/app/api/recurring_transactions.py`, `backend/app/schemas/recurring_transaction.py`
- Test: `backend/tests/test_subscription_price_change.py` (append)

**Interfaces:**
- Consumes: `.last_price_change_at`, `.price_change_acknowledged_at`, `.previous_amount` (Task 3).
- Produces:
  - `RecurringTransactionResponse` gains `is_subscription`, `detected`, `include_in_forecast`, `last_price_change_at`, `price_change_acknowledged_at`, `previous_amount`.
  - `RecurringTransactionCreate`/`Update` gain optional `is_subscription: bool = False` and `include_in_forecast: bool = True`, so a bill can be hand-flagged.
  - `POST /api/recurring-transactions/{recurring_id}/acknowledge-price-change` → `RecurringTransactionResponse`.

- [ ] **Step 1: Write the failing test**

Append to `backend/tests/test_subscription_price_change.py`:

```python
async def test_the_response_carries_what_the_badge_needs(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.flush()
    await rms.apply_price_change(session, bill, Decimal("44.90"))
    await session.commit()

    listed = (
        await client.get("/api/recurring-transactions", headers=auth_headers)
    ).json()
    row = next(item for item in listed if item["id"] == str(bill.id))
    assert row["is_subscription"] is True
    assert row["previous_amount"] == "39.90"
    assert row["last_price_change_at"] is not None
    assert row["price_change_acknowledged_at"] is None


async def test_acknowledging_clears_the_badge(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.flush()
    await rms.apply_price_change(session, bill, Decimal("44.90"))
    await session.commit()

    response = await client.post(
        f"/api/recurring-transactions/{bill.id}/acknowledge-price-change",
        headers=auth_headers,
    )
    assert response.status_code == 200
    body = response.json()
    assert body["price_change_acknowledged_at"] is not None
    # The history is not erased — only the badge is dismissed.
    assert body["previous_amount"] == "39.90"


async def test_a_viewer_cannot_dismiss_a_badge(
    client, session, viewer_auth_headers, test_user, test_workspace, test_account
):
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.commit()

    response = await client.post(
        f"/api/recurring-transactions/{bill.id}/acknowledge-price-change",
        headers=viewer_auth_headers,
    )
    assert response.status_code == 403
```

The list route's path may be `""` rather than `"/api/recurring-transactions"` with a trailing slash — check the file and use the URL its existing tests in `tests/test_recurring_api.py` use.

- [ ] **Step 2: Run and watch it fail**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_price_change.py -q -k badge or response_carries`
Expected: FAIL — `KeyError: 'is_subscription'`, then 404 on the acknowledge route.

- [ ] **Step 3: Extend the schemas**

In `backend/app/schemas/recurring_transaction.py`, add to the response model:

```python
    is_subscription: bool
    detected: bool
    include_in_forecast: bool
    last_price_change_at: Optional[datetime] = None
    price_change_acknowledged_at: Optional[datetime] = None
    previous_amount: Optional[Decimal] = None
```

and to the create/update models (defaults keep every existing client's payload valid):

```python
    is_subscription: bool = False
    include_in_forecast: bool = True
```

`detected` is deliberately absent from the input models: provenance is ours to state, not the client's.

- [ ] **Step 4: Add the route**

In `backend/app/api/recurring_transactions.py`, alongside the other `/{recurring_id}` routes:

```python
@router.post(
    "/{recurring_id}/acknowledge-price-change",
    response_model=RecurringTransactionResponse,
)
async def acknowledge_price_change(
    recurring_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Dismiss the price-change badge without erasing the change.

    Only `price_change_acknowledged_at` moves. `previous_amount` and the
    event stay, because "I have seen this" is not "this did not happen".
    """
    recurring = (
        await session.execute(
            select(RecurringTransaction).where(
                RecurringTransaction.id == recurring_id,
                RecurringTransaction.workspace_id == ctx.workspace.id,
            )
        )
    ).scalar_one_or_none()
    if recurring is None:
        raise HTTPException(status_code=404, detail="Recurring transaction not found")
    recurring.price_change_acknowledged_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(recurring)
    return recurring
```

- [ ] **Step 5: Run and watch it pass**

Run: `cd backend && uv run --extra dev pytest tests/test_subscription_price_change.py tests/test_recurring_api.py -q`
Expected: PASS, including all 15 pre-existing `test_recurring_api.py` tests.

- [ ] **Step 6: Commit — backend complete**

```bash
cd backend && uv run --extra dev ruff check . && uv run ty check . && uv lock --check && uv run --extra dev pytest -q
git add backend
git commit -m "feat(subscriptions): let a person dismiss a price-change badge"
```

Expected: the full backend suite green with coverage at or above 60%.

---

### Task 10: Frontend types, API client, and i18n keys

**Files:**
- Modify: `frontend/src/types/index.ts`, `frontend/src/lib/api.ts`, all 15 `frontend/src/locales/*.json`
- Test: `frontend/src/locales/i18n.test.ts` (existing — must stay green)

**Interfaces:**
- Consumes: the endpoints from Tasks 5, 6, 9.
- Produces:
  - `SubscriptionCandidate` interface.
  - `RecurringTransaction` gains `is_subscription`, `detected`, `include_in_forecast`, `last_price_change_at`, `price_change_acknowledged_at`, `previous_amount`.
  - `subscriptions` API object: `detect()`, `candidates()`, `confirm(id, body)`, `decline(id)`, `acknowledgePriceChange(id)`.
  - i18n keys under `recurring.subscriptions.*` and one `reconciliation.actions.price_changed`.

- [ ] **Step 1: Add the types**

In `frontend/src/types/index.ts`, next to the existing `RecurringTransaction` interface (~line 591):

```ts
export type SubscriptionCadence =
  | 'weekly'
  | 'biweekly'
  | 'monthly'
  | 'quarterly'
  | 'semiannual'
  | 'yearly'

export interface SubscriptionCandidate {
  id: string
  merchant_key: string
  display_name: string
  currency: string
  account_id: string | null
  cadence: SubscriptionCadence
  median_interval_days: number
  latest_amount: string
  first_seen: string
  last_seen: string
  occurrence_count: number
  scores: {
    cadence_consistency: number
    occurrence_count: number
    amount_stability: number
  }
  status: 'pending' | 'confirmed' | 'declined'
  created_at: string
}

export interface DetectionSummary {
  created: number
  updated: number
  skipped: number
}
```

`RecurringTransaction.frequency` is already typed as the same six values — reuse `SubscriptionCadence` there only if it does not churn the diff; otherwise leave it alone. Add to `RecurringTransaction`:

```ts
  is_subscription: boolean
  detected: boolean
  include_in_forecast: boolean
  last_price_change_at: string | null
  price_change_acknowledged_at: string | null
  previous_amount: string | null
```

- [ ] **Step 2: Add the API client**

In `frontend/src/lib/api.ts`, below the existing `recurring` object (~line 1127), following its exact `const { data } = await api.<verb>(...)` / `return data` shape:

```ts
export const subscriptions = {
  detect: async (): Promise<DetectionSummary> => {
    const { data } = await api.post('/recurring-transactions/detect')
    return data
  },
  candidates: async (): Promise<SubscriptionCandidate[]> => {
    const { data } = await api.get('/recurring-transactions/candidates')
    return data
  },
  confirm: async (
    id: string,
    body: { mode: 'bill' | 'watch'; category_id?: string | null },
  ): Promise<RecurringTransaction> => {
    const { data } = await api.post(
      `/recurring-transactions/candidates/${id}/confirm`,
      body,
    )
    return data
  },
  decline: async (id: string): Promise<void> => {
    await api.post(`/recurring-transactions/candidates/${id}/decline`)
  },
  acknowledgePriceChange: async (id: string): Promise<RecurringTransaction> => {
    const { data } = await api.post(
      `/recurring-transactions/${id}/acknowledge-price-change`,
    )
    return data
  },
}
```

Add `DetectionSummary` and `SubscriptionCandidate` to the file's existing type import from `@/types`.

- [ ] **Step 3: Add the i18n keys to en.json**

In `frontend/src/locales/en.json`, inside the existing `"recurring"` object:

```json
    "subscriptions": {
      "title": "Detected subscriptions",
      "subtitle": "Charges that look like they repeat. Nothing is added until you say so.",
      "scan": "Scan history",
      "scanning": "Scanning…",
      "noneFound": "No new repeating charges found.",
      "evidence": "{{count}} charges since {{since}}, every {{days}} days",
      "amountStability": "amounts within {{percent}}%",
      "trackAsBill": "Track as bill",
      "watchOnly": "Watch only",
      "notRecurring": "Not recurring",
      "watchOnlyHint": "Tracked and price-watched, kept out of forecasts.",
      "confirmed": "Now tracking {{name}}",
      "declined": "Won't suggest {{name}} again",
      "priceChanged": "was {{amount}}",
      "dismissPriceChange": "Dismiss price change"
    }
```

And inside the existing `"reconciliation"` object, in whatever action-label map it already has (find it: `grep -n '"unlinked"' src/locales/en.json`):

```json
      "price_changed": "Price changed"
```

- [ ] **Step 4: Copy the keys into the other 14 locales**

Run this from `frontend/`, which inserts the same English strings into every other locale at the matching path:

```bash
python3 - <<'PY'
import json, pathlib
en = json.loads(pathlib.Path('src/locales/en.json').read_text())
subs = en['recurring']['subscriptions']
action = en['reconciliation']
for path in sorted(pathlib.Path('src/locales').glob('*.json')):
    if path.name == 'en.json':
        continue
    data = json.loads(path.read_text())
    data.setdefault('recurring', {})['subscriptions'] = subs
    # Mirror the action label into the same nested key en uses.
    print(path.name, 'updated')
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n')
PY
```

The script handles `recurring.subscriptions` mechanically. Add the single `price_changed` action label by hand in each file, at the same nesting depth `en.json` uses — the map's path differs per file only in indentation, and one grep per file confirms it.

- [ ] **Step 5: Run the locale parity test**

Run: `cd frontend && npx vitest run src/locales/i18n.test.ts`
Expected: PASS. This test asserts parity in both directions across all 15 files, so it is the gate for this step. If it reports "Extra keys in X not in en", the script wrote a key `en.json` lacks; if "Keys missing in X", a file was skipped.

- [ ] **Step 6: Type-check and commit**

Run: `cd frontend && npm run typecheck && npm run lint -- --max-warnings=0`
Expected: clean.

```bash
git add frontend/src/types/index.ts frontend/src/lib/api.ts frontend/src/locales
git commit -m "feat(subscriptions): types, client and copy for the candidate queue"
```

---

### Task 11: Detected-subscriptions card

**Files:**
- Create: `frontend/src/components/detected-subscriptions.tsx`, `frontend/src/components/detected-subscriptions.test.tsx`
- Modify: `frontend/src/pages/recurring.tsx`

**Interfaces:**
- Consumes: `subscriptions` client and `SubscriptionCandidate` (Task 10).
- Produces: `<DetectedSubscriptions />` — self-contained, own queries and mutations, renders nothing when there are no pending candidates.

- [ ] **Step 1: Write the failing test**

Create `frontend/src/components/detected-subscriptions.test.tsx`:

```tsx
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen, waitFor } from '@testing-library/react'

import { renderWithProviders, t } from '@/test/utils'
import { DetectedSubscriptions } from './detected-subscriptions'
import { subscriptions } from '@/lib/api'

vi.mock('@/lib/api', () => ({
  subscriptions: {
    candidates: vi.fn(),
    detect: vi.fn(),
    confirm: vi.fn(),
    decline: vi.fn(),
  },
}))

const candidate = {
  id: 'c1',
  merchant_key: 'netflix',
  display_name: 'NETFLIX.COM',
  currency: 'BRL',
  account_id: null,
  cadence: 'monthly' as const,
  median_interval_days: 30,
  latest_amount: '39.90',
  first_seen: '2026-01-05',
  last_seen: '2026-06-05',
  occurrence_count: 6,
  scores: { cadence_consistency: 1, occurrence_count: 6, amount_stability: 0.98 },
  status: 'pending' as const,
  created_at: '2026-06-06T00:00:00Z',
}

describe('DetectedSubscriptions', () => {
  beforeEach(() => vi.clearAllMocks())

  it('renders nothing when there is nothing to decide', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([])
    const { container } = renderWithProviders(<DetectedSubscriptions />)
    await waitFor(() => expect(subscriptions.candidates).toHaveBeenCalled())
    expect(container.querySelector('[data-testid="detected-subscriptions"]')).toBeNull()
  })

  it('shows a candidate with its evidence and three answers', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    renderWithProviders(<DetectedSubscriptions />)

    expect(await screen.findByText('NETFLIX.COM')).toBeInTheDocument()
    expect(screen.getByText(/6 charges since/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('recurring.subscriptions.trackAsBill') })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('recurring.subscriptions.watchOnly') })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: t('recurring.subscriptions.notRecurring') })).toBeInTheDocument()
  })

  it('confirms as a bill', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.confirm).mockResolvedValue({} as never)
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: t('recurring.subscriptions.trackAsBill') }))

    expect(subscriptions.confirm).toHaveBeenCalledWith('c1', { mode: 'bill' })
  })

  it('confirms as watch-only', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.confirm).mockResolvedValue({} as never)
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: t('recurring.subscriptions.watchOnly') }))

    expect(subscriptions.confirm).toHaveBeenCalledWith('c1', { mode: 'watch' })
  })

  it('declines', async () => {
    vi.mocked(subscriptions.candidates).mockResolvedValue([candidate])
    vi.mocked(subscriptions.decline).mockResolvedValue(undefined)
    const { user } = renderWithProviders(<DetectedSubscriptions />)

    await user.click(await screen.findByRole('button', { name: t('recurring.subscriptions.notRecurring') }))

    expect(subscriptions.decline).toHaveBeenCalledWith('c1')
  })
})
```

- [ ] **Step 2: Run and watch it fail**

Run: `cd frontend && npx vitest run src/components/detected-subscriptions.test.tsx`
Expected: FAIL — cannot resolve `./detected-subscriptions`.

- [ ] **Step 3: Implement**

Create `frontend/src/components/detected-subscriptions.tsx`:

```tsx
/**
 * Proposals, not decisions.
 *
 * The card is absent rather than empty when there is nothing pending: a
 * permanent "no subscriptions detected" panel is a thing to scroll past
 * forever, and the scan button lives on the Recurring page header instead.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { subscriptions } from '@/lib/api'
import type { SubscriptionCandidate } from '@/types'

export function DetectedSubscriptions() {
  const { t, i18n } = useTranslation()
  const queryClient = useQueryClient()

  const { data: candidates = [] } = useQuery({
    queryKey: ['subscription-candidates'],
    queryFn: subscriptions.candidates,
  })

  const invalidate = () => {
    void queryClient.invalidateQueries({ queryKey: ['subscription-candidates'] })
    void queryClient.invalidateQueries({ queryKey: ['recurring'] })
  }

  const confirm = useMutation({
    mutationFn: ({ id, mode }: { id: string; mode: 'bill' | 'watch' }) =>
      subscriptions.confirm(id, { mode }),
    onSuccess: invalidate,
  })
  const decline = useMutation({
    mutationFn: (id: string) => subscriptions.decline(id),
    onSuccess: invalidate,
  })

  if (candidates.length === 0) return null

  const pending = confirm.isPending || decline.isPending

  return (
    <div
      data-testid="detected-subscriptions"
      className="mb-6 rounded-lg border border-border bg-card p-4"
    >
      <h2 className="text-lg font-semibold">{t('recurring.subscriptions.title')}</h2>
      <p className="mb-4 text-sm text-muted-foreground">
        {t('recurring.subscriptions.subtitle')}
      </p>
      <ul className="space-y-3">
        {candidates.map((candidate) => (
          <li
            key={candidate.id}
            className="flex flex-wrap items-center justify-between gap-3 rounded-md border border-border p-3"
          >
            <div className="min-w-0">
              <p className="truncate font-medium">{candidate.display_name}</p>
              <p className="text-sm text-muted-foreground">
                {t('recurring.subscriptions.evidence', {
                  count: candidate.occurrence_count,
                  since: new Date(candidate.first_seen).toLocaleDateString(
                    i18n.language,
                    { month: 'short', year: 'numeric' },
                  ),
                  days: candidate.median_interval_days,
                })}
                {' · '}
                {t('recurring.subscriptions.amountStability', {
                  percent: Math.round((1 - candidate.scores.amount_stability) * 100),
                })}
              </p>
              <p className="text-sm">
                {candidate.latest_amount} {candidate.currency} ·{' '}
                {t(`recurring.${candidate.cadence}`)}
              </p>
            </div>
            <div className="flex gap-2">
              <button
                type="button"
                disabled={pending}
                onClick={() => confirm.mutate({ id: candidate.id, mode: 'bill' })}
                className="rounded-md bg-primary px-3 py-1.5 text-sm text-primary-foreground disabled:opacity-50"
              >
                {t('recurring.subscriptions.trackAsBill')}
              </button>
              <button
                type="button"
                disabled={pending}
                title={t('recurring.subscriptions.watchOnlyHint')}
                onClick={() => confirm.mutate({ id: candidate.id, mode: 'watch' })}
                className="rounded-md border border-border px-3 py-1.5 text-sm disabled:opacity-50"
              >
                {t('recurring.subscriptions.watchOnly')}
              </button>
              <button
                type="button"
                disabled={pending}
                onClick={() => decline.mutate(candidate.id)}
                className="rounded-md px-3 py-1.5 text-sm text-muted-foreground disabled:opacity-50"
              >
                {t('recurring.subscriptions.notRecurring')}
              </button>
            </div>
          </li>
        ))}
      </ul>
    </div>
  )
}
```

The Tailwind class names above follow the semantic tokens (`bg-card`, `text-muted-foreground`, `border-border`). Before writing, open `src/pages/reconciliation-queue.tsx` and match whatever button component and class conventions that page uses rather than these hand-rolled `<button>`s if it has a shared `Button`.

`SubscriptionCandidate` is annotated implicitly via the query's return type; if `candidates.map` complains, annotate `useQuery<SubscriptionCandidate[]>`.

- [ ] **Step 4: Run and watch it pass**

Run: `cd frontend && npx vitest run src/components/detected-subscriptions.test.tsx`
Expected: PASS, 5 passed.

- [ ] **Step 5: Mount it on the Recurring page**

In `frontend/src/pages/recurring.tsx`, import the component and render it immediately above the existing recurring table, plus a scan button in the page header:

```tsx
import { DetectedSubscriptions } from '@/components/detected-subscriptions'
```

```tsx
      <DetectedSubscriptions />
```

For the scan action, add to the page's header actions:

```tsx
      <button
        type="button"
        onClick={() => scan.mutate()}
        disabled={scan.isPending}
        className="rounded-md border border-border px-3 py-1.5 text-sm"
      >
        {scan.isPending
          ? t('recurring.subscriptions.scanning')
          : t('recurring.subscriptions.scan')}
      </button>
```

with, in the page component:

```tsx
  const scan = useMutation({
    mutationFn: subscriptions.detect,
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: ['subscription-candidates'] }),
  })
```

Read the page first: it already has a `queryClient` and a header-actions region, and both should be reused rather than added a second time.

- [ ] **Step 6: Build and commit**

Run: `cd frontend && npm run lint -- --max-warnings=0 && npm run build`
Expected: clean build.

```bash
git add frontend/src/components/detected-subscriptions.tsx frontend/src/components/detected-subscriptions.test.tsx frontend/src/pages/recurring.tsx
git commit -m "feat(subscriptions): offer detected subscriptions on the Recurring page"
```

---

### Task 12: Price-change badge and history entry

**Files:**
- Create: `frontend/src/components/price-change-badge.tsx`, `frontend/src/components/price-change-badge.test.tsx`
- Modify: `frontend/src/pages/recurring.tsx`, `frontend/src/pages/reconciliation-history.tsx`

**Interfaces:**
- Consumes: `RecurringTransaction`'s new fields and `subscriptions.acknowledgePriceChange` (Task 10).
- Produces: `<PriceChangeBadge recurring={...} />` — renders `null` unless `last_price_change_at` is set and newer than `price_change_acknowledged_at`.

- [ ] **Step 1: Write the failing test**

Create `frontend/src/components/price-change-badge.test.tsx`:

```tsx
import { describe, expect, it, vi, beforeEach } from 'vitest'
import { screen } from '@testing-library/react'

import { renderWithProviders, t } from '@/test/utils'
import { PriceChangeBadge } from './price-change-badge'
import { subscriptions } from '@/lib/api'
import type { RecurringTransaction } from '@/types'

vi.mock('@/lib/api', () => ({
  subscriptions: { acknowledgePriceChange: vi.fn() },
}))

function bill(overrides: Partial<RecurringTransaction> = {}) {
  return {
    id: 'r1',
    description: 'Netflix',
    amount: '44.90',
    currency: 'BRL',
    is_subscription: true,
    previous_amount: '39.90',
    last_price_change_at: '2026-06-05T12:00:00Z',
    price_change_acknowledged_at: null,
    ...overrides,
  } as RecurringTransaction
}

describe('PriceChangeBadge', () => {
  beforeEach(() => vi.clearAllMocks())

  it('shows the old price when the change is unacknowledged', () => {
    renderWithProviders(<PriceChangeBadge recurring={bill()} />)
    expect(
      screen.getByText(t('recurring.subscriptions.priceChanged', { amount: '39.90' })),
    ).toBeInTheDocument()
  })

  it('is absent once acknowledged', () => {
    const { container } = renderWithProviders(
      <PriceChangeBadge
        recurring={bill({ price_change_acknowledged_at: '2026-06-06T12:00:00Z' })}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('is absent when the price never changed', () => {
    const { container } = renderWithProviders(
      <PriceChangeBadge
        recurring={bill({ last_price_change_at: null, previous_amount: null })}
      />,
    )
    expect(container).toBeEmptyDOMElement()
  })

  it('reappears when the price changes again after an acknowledgement', () => {
    renderWithProviders(
      <PriceChangeBadge
        recurring={bill({
          price_change_acknowledged_at: '2026-05-01T00:00:00Z',
          last_price_change_at: '2026-06-05T12:00:00Z',
        })}
      />,
    )
    expect(
      screen.getByText(t('recurring.subscriptions.priceChanged', { amount: '39.90' })),
    ).toBeInTheDocument()
  })

  it('dismisses', async () => {
    vi.mocked(subscriptions.acknowledgePriceChange).mockResolvedValue({} as never)
    const { user } = renderWithProviders(<PriceChangeBadge recurring={bill()} />)

    await user.click(
      screen.getByRole('button', { name: t('recurring.subscriptions.dismissPriceChange') }),
    )

    expect(subscriptions.acknowledgePriceChange).toHaveBeenCalledWith('r1')
  })
})
```

- [ ] **Step 2: Run and watch it fail**

Run: `cd frontend && npx vitest run src/components/price-change-badge.test.tsx`
Expected: FAIL — cannot resolve `./price-change-badge`.

- [ ] **Step 3: Implement**

Create `frontend/src/components/price-change-badge.tsx`:

```tsx
/**
 * "This got more expensive", derived rather than stored.
 *
 * Two timestamps decide whether to show: the badge is visible when the last
 * change is newer than the last acknowledgement. A stored boolean would need
 * clearing on every new change and would eventually disagree with the dates.
 */
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useTranslation } from 'react-i18next'

import { subscriptions } from '@/lib/api'
import type { RecurringTransaction } from '@/types'

export function PriceChangeBadge({ recurring }: { recurring: RecurringTransaction }) {
  const { t } = useTranslation()
  const queryClient = useQueryClient()

  const acknowledge = useMutation({
    mutationFn: () => subscriptions.acknowledgePriceChange(recurring.id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['recurring'] }),
  })

  const changedAt = recurring.last_price_change_at
  if (!changedAt || !recurring.previous_amount) return null
  const seenAt = recurring.price_change_acknowledged_at
  if (seenAt && new Date(seenAt) >= new Date(changedAt)) return null

  return (
    <span className="inline-flex items-center gap-1 rounded-full bg-amber-100 px-2 py-0.5 text-xs text-amber-900 dark:bg-amber-900/30 dark:text-amber-200">
      ↑ {t('recurring.subscriptions.priceChanged', { amount: recurring.previous_amount })}
      <button
        type="button"
        aria-label={t('recurring.subscriptions.dismissPriceChange')}
        onClick={() => acknowledge.mutate()}
        disabled={acknowledge.isPending}
        className="ml-1 opacity-70 hover:opacity-100 disabled:opacity-40"
      >
        ×
      </button>
    </span>
  )
}
```

- [ ] **Step 4: Run and watch it pass**

Run: `cd frontend && npx vitest run src/components/price-change-badge.test.tsx`
Expected: PASS, 5 passed.

- [ ] **Step 5: Render it in the recurring table and add the history label**

In `frontend/src/pages/recurring.tsx`, in the row's description cell:

```tsx
                    <PriceChangeBadge recurring={item} />
```

In `frontend/src/pages/reconciliation-history.tsx`, find the action → `{icon, tone}` map (`grep -n "unlinked" src/pages/reconciliation-history.tsx`) and add an entry keyed `price_changed`, reusing an icon already imported in that file (e.g. `TrendingUp` if lucide-react is already the source) and the `warning`/`amber` tone the map's neighbours use. Its label comes from the `reconciliation.actions.price_changed` key added in Task 10.

- [ ] **Step 6: Full frontend gate**

Run: `cd frontend && npm run lint -- --max-warnings=0 && npm run typecheck && npm test`
Expected: the whole suite green, including `src/locales/i18n.test.ts`.

- [ ] **Step 7: Commit**

```bash
git add frontend/src/components/price-change-badge.tsx frontend/src/components/price-change-badge.test.tsx frontend/src/pages/recurring.tsx frontend/src/pages/reconciliation-history.tsx
git commit -m "feat(subscriptions): flag a subscription whose price changed"
```

- [ ] **Step 8: Verify end to end against the running stack**

```bash
cd /Applications/MAMP/htdocs/tom/securo
docker compose up -d --build
docker compose exec -T backend alembic current
```

Then in the app: open the Recurring page, click **Scan history**, and confirm one candidate as a bill. Expected: the candidate disappears from the card, a new row appears in the table flagged as a subscription, and the charges that justified it now show as linked on the Transactions page.

---

## Self-Review

**Spec coverage.** Every section maps to a task: Detection → 1, 2, 4; scope/grouping/cadence/gates/evidence → 4 (thresholds in 2); Price changes → 8; the `price_changed` event and widened CHECK → 3 and 8; Data model → 3; No data loss → 3 Step 9's down/up round trip; API's five routes → 5, 6, 9; "no module gate" → Global Constraints; Frontend → 11, 12; Testing → the test step of every task, with the RFC's named cases (clean monthly, jittery monthly, weekly, yearly, supermarket rejected, already tracked, declined-never-again) in Tasks 2 and 4 and the three price cases in Task 8. Out of scope stays out: no celery-beat entry, no ML, no cancel flow.

**Two gaps I found and closed while reviewing.** The RFC's "English strings only" was contradicted by `src/locales/i18n.test.ts`, which asserts key parity across all 15 locales — the spec is now corrected and Task 10 Step 4 carries the mechanical copy. And the badge's "was 10.99" had no data source: the RFC assumed the amount could be read back, which would cost a query per row on a page listing every bill, so `previous_amount` is now a sixth column.

**Known soft spots, flagged rather than hidden.** Task 7's test calls a forecasting entry point by a name that must be verified against the real service first — the step says so explicitly. Task 11 and 12's Tailwind classes and the `reconciliation-history.tsx` icon map are written from the repo's conventions rather than from those files' current text; both steps instruct reading the file before editing. Task 3's migration has a deliberately noted ruff issue (an unused loop variable) for the implementer to simplify, rather than shipping code I have not linted as though I had.
