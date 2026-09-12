"""The candidate queue over HTTP, including who is allowed to answer it."""
from datetime import date
from decimal import Decimal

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
