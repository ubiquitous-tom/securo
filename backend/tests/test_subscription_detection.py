"""Detection: the schema it needs, then the decisions it makes."""
from datetime import date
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
        scores={
            "cadence_consistency": 1.0,
            "occurrence_count": 3,
            "amount_stability": 0.0,
        },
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
