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


async def test_the_response_carries_what_the_badge_needs(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    # The badge is drawn entirely from the list response: without these six
    # fields the frontend would need a second request per row to learn that
    # anything changed.
    bill = _bill(
        test_user, test_workspace, test_account,
        is_subscription=True, detected=True, include_in_forecast=False,
    )
    session.add(bill)
    await session.flush()
    await rms.apply_price_change(session, bill, Decimal("44.90"))
    await session.commit()

    resp = await client.get("/api/recurring-transactions", headers=auth_headers)

    assert resp.status_code == 200
    row = next(r for r in resp.json() if r["id"] == str(bill.id))
    assert row["is_subscription"] is True
    assert row["detected"] is True
    assert row["include_in_forecast"] is False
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

    resp = await client.post(
        f"/api/recurring-transactions/{bill.id}/acknowledge-price-change",
        headers=auth_headers,
    )

    assert resp.status_code == 200
    body = resp.json()
    assert body["price_change_acknowledged_at"] is not None
    # "I have seen this" is not "this did not happen": the old price and the
    # timestamp stay, so the history still reads correctly.
    assert body["previous_amount"] == "39.90"
    assert body["last_price_change_at"] is not None


async def test_a_viewer_cannot_dismiss_a_badge(
    client, session, viewer_auth_headers, test_user, test_workspace, test_account
):
    bill = _bill(test_user, test_workspace, test_account, is_subscription=True)
    session.add(bill)
    await session.flush()
    await rms.apply_price_change(session, bill, Decimal("44.90"))
    await session.commit()

    resp = await client.post(
        f"/api/recurring-transactions/{bill.id}/acknowledge-price-change",
        headers=viewer_auth_headers,
    )

    assert resp.status_code == 403
    await session.refresh(bill)
    assert bill.price_change_acknowledged_at is None
