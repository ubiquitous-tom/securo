"""The candidate queue over HTTP, including who is allowed to answer it."""
from datetime import date
from decimal import Decimal

from sqlalchemy import select

from app.models.recurring_transaction import RecurringTransaction
from app.models.subscription_candidate import SubscriptionCandidate
from app.models.transaction import Transaction


async def _seed_monthly(
    session, user, workspace, account, description="NETFLIX.COM 4805*1234"
):
    session.add_all(
        Transaction(
            user_id=user.id,
            workspace_id=workspace.id,
            account_id=account.id,
            description=description,
            original_description=description,
            amount=Decimal("39.90"),
            currency="BRL",
            type="debit",
            source="manual",
            status="posted",
            date=date(2026, 1 + offset, 5),
        )
        for offset in range(6)
    )
    await session.commit()


async def test_detect_then_list_returns_the_pending_candidate(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    await _seed_monthly(session, test_user, test_workspace, test_account)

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


async def test_the_descriptor_rides_along_only_when_it_adds_something(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    # With no payee the headline already *is* the descriptor, so repeating it
    # would be noise.
    await _seed_monthly(session, test_user, test_workspace, test_account)
    await client.post("/api/recurring-transactions/detect", headers=auth_headers)

    body = (
        await client.get(
            "/api/recurring-transactions/candidates", headers=auth_headers
        )
    ).json()
    assert body[0]["descriptor"] is None

    # Give the same charges a payee and the headline becomes the payee, so the
    # bank's wording is the thing that would otherwise be lost.
    await session.execute(
        Transaction.__table__.update().values(payee="Fidelity")
    )
    await session.commit()
    await client.post("/api/recurring-transactions/detect", headers=auth_headers)

    body = (
        await client.get(
            "/api/recurring-transactions/candidates", headers=auth_headers
        )
    ).json()
    assert body[0]["display_name"] == "Fidelity"
    assert body[0]["descriptor"] == "NETFLIX.COM 4805*1234"


async def test_a_viewer_may_read_the_queue_but_not_run_detection(
    client, session, viewer_auth_headers, test_user, test_workspace, test_account
):
    await _seed_monthly(session, test_user, test_workspace, test_account)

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


async def _detect_one(client, auth_headers, session, user, workspace, account):
    await _seed_monthly(session, user, workspace, account)
    await client.post("/api/recurring-transactions/detect", headers=auth_headers)
    return (await session.execute(select(SubscriptionCandidate))).scalar_one()


async def test_confirming_as_a_bill_creates_a_forecast_joining_subscription(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_user, test_workspace, test_account
    )
    last_seen = candidate.last_seen

    response = await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/confirm",
        headers=auth_headers,
        json={"mode": "bill"},
    )
    assert response.status_code == 201

    recurring = (await session.execute(select(RecurringTransaction))).scalar_one()
    assert recurring.is_subscription is True
    assert recurring.detected is True
    assert recurring.include_in_forecast is True
    assert recurring.frequency == "monthly"
    assert recurring.amount == Decimal("39.90")
    # The bank sends the real charge; generating a placeholder too would
    # double-count it.
    assert recurring.auto_generate is False
    assert recurring.next_occurrence > last_seen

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
    client, session, auth_headers, test_user, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_user, test_workspace, test_account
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
    client, session, auth_headers, test_user, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_user, test_workspace, test_account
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
    client, session, auth_headers, viewer_auth_headers,
    test_user, test_workspace, test_account,
):
    candidate = await _detect_one(
        client, auth_headers, session, test_user, test_workspace, test_account
    )

    for suffix in ("confirm", "decline"):
        response = await client.post(
            f"/api/recurring-transactions/candidates/{candidate.id}/{suffix}",
            headers=viewer_auth_headers,
            json={"mode": "bill"},
        )
        assert response.status_code == 403


async def test_answering_a_candidate_twice_is_a_conflict(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    candidate = await _detect_one(
        client, auth_headers, session, test_user, test_workspace, test_account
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


async def test_confirming_over_an_archived_bill_of_the_same_name_is_a_conflict(
    client, session, auth_headers, test_user, test_workspace, test_account
):
    """The one way `uq_recurring_tx` can bite.

    An *active* bill with this merchant is filtered out by
    `_tracked_merchant_keys` before a candidate is ever proposed. An archived
    one is not, so detection re-offers it and the insert collides on
    (user_id, description, frequency, start_date).
    """
    candidate = await _detect_one(
        client, auth_headers, session, test_user, test_workspace, test_account
    )
    session.add(
        RecurringTransaction(
            user_id=test_user.id,
            workspace_id=test_workspace.id,
            account_id=test_account.id,
            description=candidate.display_name,
            amount=Decimal("29.90"),
            currency="BRL",
            type="debit",
            frequency=candidate.cadence,
            start_date=candidate.first_seen,
            next_occurrence=candidate.last_seen,
            is_active=False,
        )
    )
    await session.commit()

    response = await client.post(
        f"/api/recurring-transactions/candidates/{candidate.id}/confirm",
        headers=auth_headers,
        json={"mode": "bill"},
    )
    assert response.status_code == 409
    assert "already exists" in response.json()["detail"]
