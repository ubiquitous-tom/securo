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
from app.models.transaction import Transaction
from app.services import subscription_detection_service as detection
from app.services import transaction_calendar_service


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


def _charge(user, workspace, account, description, amount, when, **kwargs):
    # `user_id` is not optional: it is NOT NULL, and `workspace_autostamp`
    # derives `workspace_id` from it on insert.
    return Transaction(
        user_id=user.id,
        workspace_id=workspace.id,
        account_id=account.id,
        description=description,
        original_description=description,
        amount=Decimal(amount),
        currency="BRL",
        type="debit",
        source="manual",
        status="posted",
        date=when,
        **kwargs,
    )


async def _monthly(session, user, workspace, account, description, amount, months=6):
    rows = [
        _charge(user, workspace, account, description, amount, date(2026, 1 + offset, 5))
        for offset in range(months)
    ]
    session.add_all(rows)
    await session.flush()
    return rows


async def test_a_clean_monthly_series_becomes_one_pending_candidate(
    session, test_user, test_workspace, test_account
):
    await _monthly(
        session, test_user, test_workspace, test_account,
        "NETFLIX.COM 4805*1234", "39.90",
    )

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 1
    candidate = (await session.execute(select(SubscriptionCandidate))).scalar_one()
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


async def test_the_payee_names_the_candidate_when_the_descriptor_does_not(
    session, test_user, test_workspace, test_account
):
    # A bank descriptor can be a form letter: Wells Fargo opens every ACH row
    # with "RECURRING PAYMENT AUTHORIZED ON", which identifies nobody. The
    # payee is the user's own answer, so it wins.
    rows = [
        _charge(
            test_user, test_workspace, test_account,
            "RECURRING PAYMENT AUTHORIZED ON 03/14 SP APPLE.COM/BILL",
            "13.99", date(2026, 1 + offset, 5), payee="Apple One",
        )
        for offset in range(4)
    ]
    session.add_all(rows)
    await session.flush()

    await detection.detect(session, test_workspace.id, today=date(2026, 5, 1))

    candidate = (await session.execute(select(SubscriptionCandidate))).scalar_one()
    assert candidate.display_name == "Apple One"


async def test_the_descriptor_still_names_a_candidate_with_no_payee(
    session, test_user, test_workspace, test_account
):
    await _monthly(
        session, test_user, test_workspace, test_account,
        "NETFLIX.COM 4805*1234", "39.90", months=4,
    )

    await detection.detect(session, test_workspace.id, today=date(2026, 5, 1))

    candidate = (await session.execute(select(SubscriptionCandidate))).scalar_one()
    assert candidate.display_name == "NETFLIX.COM 4805*1234"


async def test_a_supermarket_is_not_a_subscription(
    session, test_user, test_workspace, test_account
):
    # Same merchant, irregular dates, wildly different amounts: two gates fail.
    for offset, amount in ((0, "83.20"), (9, "210.00"), (13, "45.10"), (41, "312.75")):
        session.add(
            _charge(
                test_user, test_workspace, test_account,
                "SUPERMERCADO PAO DE ACUCAR", amount,
                date(2026, 1, 3) + timedelta(days=offset),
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
        session, test_user, test_workspace, test_account,
        "NETFLIX.COM 4805*1234", "39.90",
    )
    for row in rows:
        row.recurring_transaction_id = recurring.id
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0


async def test_a_declined_candidate_is_never_offered_again(
    session, test_user, test_workspace, test_account
):
    await _monthly(
        session, test_user, test_workspace, test_account,
        "NETFLIX.COM 4805*1234", "39.90",
    )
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
    session, test_user, test_workspace, test_account
):
    await _monthly(
        session, test_user, test_workspace, test_account,
        "NETFLIX.COM 4805*1234", "39.90",
    )
    await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))
    session.add(
        _charge(
            test_user, test_workspace, test_account,
            "NETFLIX.COM 4805*1234", "44.90", date(2026, 7, 5),
        )
    )
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 8, 1))

    assert counts == {"created": 0, "updated": 1, "skipped": 0}
    candidate = (await session.execute(select(SubscriptionCandidate))).scalar_one()
    assert candidate.occurrence_count == 7
    assert candidate.latest_amount == Decimal("44.90")


async def test_transfer_legs_are_excluded(
    session, test_user, test_workspace, test_account
):
    pair = uuid.uuid4()
    rows = await _monthly(
        session, test_user, test_workspace, test_account,
        "TRANSFERENCIA POUPANCA", "500.00",
    )
    for row in rows:
        row.transfer_pair_id = pair
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0


async def test_ignored_charges_are_not_offered_as_subscriptions(
    session, test_user, test_workspace, test_account
):
    """An ignore is an answer, and detection has to hear it.

    Fidelity reports both legs of one internal movement, so a person's only
    way to silence the duplicate is the ignore flag. If a silenced charge kept
    proposing itself, the flag would look broken.
    """
    rows = await _monthly(
        session, test_user, test_workspace, test_account,
        "REDEMPTION FROM CORE ACCOUNT", "89.59",
    )
    for row in rows:
        row.is_ignored = True
    await session.flush()

    counts = await detection.detect(session, test_workspace.id, today=date(2026, 7, 1))

    assert counts["created"] == 0
    assert (await session.execute(select(SubscriptionCandidate))).first() is None


async def test_a_watch_only_subscription_is_not_projected(
    session, test_user, test_workspace, test_account
):
    """`watch` is tracked and price-watched, but never forecast.

    Both rows are identical apart from `include_in_forecast`, so the only thing
    that can separate them in the output is the predicate under test.
    """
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
            RecurringTransaction(
                description="Netflix bill", include_in_forecast=True, **shared
            ),
            RecurringTransaction(
                description="Netflix watch", include_in_forecast=False, **shared
            ),
        ]
    )
    await session.flush()

    calendar = await transaction_calendar_service.get_transaction_calendar(
        session,
        workspace_id=test_workspace.id,
        user_id=test_user.id,
        month=date(2026, 6, 1),
    )

    rendered = str(calendar)
    assert "Netflix bill" in rendered
    assert "Netflix watch" not in rendered
