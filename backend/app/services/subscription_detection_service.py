"""Find the series a person never told us about.

Detection proposes; it never creates. A candidate is a question, and the
answer lives in `status`. That is the whole reason this is a table and not a
computed list: "no, and stop asking" has to be storable.
"""
from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.recurring_transaction import RecurringTransaction
from app.models.subscription_candidate import (
    SubscriptionCandidate,
    SubscriptionCandidateTransaction,
)
from app.models.transaction import Transaction
from app.services._query_filters import is_not_ignored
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
        (
            await session.execute(
                select(Transaction).where(
                    Transaction.workspace_id == workspace_id,
                    Transaction.status == "posted",
                    Transaction.type == "debit",
                    Transaction.transfer_pair_id.is_(None),
                    # Already tracked, which also excludes generated placeholders
                    # since those carry the bill's id.
                    Transaction.recurring_transaction_id.is_(None),
                    # "Disregard this row" has to mean it everywhere. A broker
                    # that reports both legs of one internal movement (Fidelity
                    # bills a redemption and the card purchase it funded) leaves
                    # a duplicate the user can only silence by ignoring it, and
                    # a silenced charge proposing itself as a subscription makes
                    # the ignore flag look broken.
                    is_not_ignored(),
                    Transaction.date >= cutoff,
                    Transaction.date <= today,
                )
            )
        )
        .scalars()
        .all()
    )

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
        (
            await session.execute(
                select(SubscriptionCandidateTransaction.transaction_id).where(
                    SubscriptionCandidateTransaction.candidate_id == candidate.id
                )
            )
        )
        .scalars()
        .all()
    )
    if member_ids:
        await session.execute(
            update(Transaction)
            .where(Transaction.id.in_(member_ids))
            .values(
                recurring_transaction_id=recurring.id,
                **({"category_id": category_id} if category_id else {}),
            )
        )

    candidate.status = "confirmed"
    candidate.resolved_at = datetime.now(timezone.utc)
    candidate.resolved_by = user_id
    await session.flush()
    return recurring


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
        # Same precedence as `_group_key`: the payee is the person's own answer
        # to "who is this", so it beats the raw descriptor. Wells Fargo names
        # every ACH row "RECURRING PAYMENT AUTHORIZED ON …", which identifies
        # nothing; `Transaction.payee` is denormalized off the payee record, so
        # reading it costs no join.
        "display_name": (
            latest.payee or latest.original_description or latest.description or ""
        )[:200],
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
