import uuid
from datetime import date, datetime, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.module_gate import require_module
from app.services.module_service import ModuleId
from app.core.app_clock import app_today
from app.core.config import get_settings
from app.core.currency import UnsupportedCurrency
from app.core.database import get_async_session
from app.core.money import MoneyOutOfRange
from app.core.workspace_context import (
    WorkspaceContext,
    current_workspace,
    current_writable_workspace,
)
from app.models.recurring_transaction import RecurringTransaction
from app.models.subscription_candidate import (
    SubscriptionCandidate,
    SubscriptionCandidateTransaction,
)
from app.models.transaction import Transaction
from app.schemas.recurring_price_change import (
    RecurringPriceChangeHistoryRead,
    RecurringPriceChangeRead,
)
from app.schemas.recurring_transaction import (
    HolidayCalendarCountry,
    RecurringGenerateNow,
    RecurringGenerateNowRead,
    RecurringMonthSummary,
    RecurringTransactionCreate,
    RecurringTransactionRead,
    RecurringTransactionUpdate,
)
from app.schemas.subscription_candidate import (
    DetectionSummary,
    SubscriptionCandidateRead,
    SubscriptionConfirm,
)
from app.services import recurring_price_change_service, recurring_transaction_service
from app.services import subscription_detection_service as detection
from app.services.business_days import supported_holiday_calendars

router = APIRouter(
    prefix="/api/recurring-transactions", tags=["recurring-transactions"],
    dependencies=[Depends(require_module(ModuleId.RECURRING))],
)


@router.get("", response_model=list[RecurringTransactionRead])
async def list_recurring_transactions(
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    return await recurring_transaction_service.get_recurring_transactions(session, ctx.workspace.id)


@router.get("/holiday-calendars", response_model=list[HolidayCalendarCountry])
async def list_holiday_calendars(
    ctx: WorkspaceContext = Depends(current_workspace),
):
    return [
        HolidayCalendarCountry(
            country=country,
            subdivisions=[{"code": code, "name": name} for code, name in subdivisions.items()],
        )
        for country, subdivisions in supported_holiday_calendars().items()
    ]


# Read-only price-change projections. Both routes are registered before
# the "/{recurring_id}" CRUD paths, and the static "/price-changes/recent"
# comes first so its literal path can never be parsed as a UUID.
@router.get("/price-changes/recent", response_model=list[RecurringPriceChangeRead])
async def recent_price_changes(
    limit: int = Query(20, ge=1, le=50, description="Max events, newest first (1-50)"),
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Latest qualifying price change per series in the workspace, newest first."""
    return await recurring_price_change_service.get_recent_price_changes(
        session, ctx.workspace.id, limit
    )


@router.get("/summary", response_model=RecurringMonthSummary)
async def recurring_month_summary(
    month: Optional[date] = Query(None, description="Any day of the month; defaults to this month"),
    source: Optional[Literal["detected"]] = Query(
        None, description="Only the definitions Securo detected (ADR 0077)"
    ),
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Income, expenses and net the active definitions expect in one month."""
    month = month or app_today()
    # The summary reads up to a few years around the month (two matching
    # reaches of at most a year on each side, and the schedule scan), so the
    # first and last years of the calendar have nothing to read into.
    if not date.min.year + 10 <= month.year <= date.max.year - 10:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Month is out of the supported range",
        )
    return await recurring_transaction_service.get_month_summary(
        session,
        ctx.workspace.id,
        month,
        ctx.user.primary_currency or get_settings().default_currency,
        source=source,
    )


@router.get("/{recurring_id}/price-changes", response_model=RecurringPriceChangeHistoryRead)
async def recurring_price_change_history(
    recurring_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(current_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Full price-change history for one series; 404 when unknown or out of scope."""
    history = await recurring_price_change_service.get_price_history(
        session, recurring_id, ctx.workspace.id
    )
    if history is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recurring transaction not found")
    return history


@router.post("", response_model=RecurringTransactionRead, status_code=status.HTTP_201_CREATED)
async def create_recurring_transaction(
    data: RecurringTransactionCreate,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    try:
        return await recurring_transaction_service.create_recurring_transaction(
            session, ctx.workspace.id, ctx.user_id, data
        )
    except recurring_transaction_service.RecurringConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except (
        MoneyOutOfRange, UnsupportedCurrency, recurring_transaction_service.RecurringDateRangeError
    ) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))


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
    # Correlated, not stored: the descriptor belongs to the transactions, so
    # reading it here means it can never disagree with them.
    descriptor = (
        select(Transaction.original_description)
        .join(
            SubscriptionCandidateTransaction,
            SubscriptionCandidateTransaction.transaction_id == Transaction.id,
        )
        .where(SubscriptionCandidateTransaction.candidate_id == SubscriptionCandidate.id)
        .order_by(Transaction.date.desc())
        .limit(1)
        .scalar_subquery()
    )
    result = await session.execute(
        select(SubscriptionCandidate, descriptor)
        .where(
            SubscriptionCandidate.workspace_id == ctx.workspace.id,
            SubscriptionCandidate.status == "pending",
        )
        .order_by(SubscriptionCandidate.last_seen.desc())
    )
    out = []
    for candidate, raw in result.all():
        read = SubscriptionCandidateRead.model_validate(candidate)
        # Only when it adds something. Repeating the headline underneath it is
        # noise, and noise is what the payee preference was meant to remove.
        read.descriptor = raw if raw and raw != candidate.display_name else None
        out.append(read)
    return out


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
    response_model=RecurringTransactionRead,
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
    try:
        async with session.begin_nested():
            recurring = await detection.confirm(
                session,
                candidate,
                user_id=ctx.user_id,
                mode=payload.mode,
                category_id=payload.category_id,
            )
    except IntegrityError:
        # `uq_recurring_tx` is (user_id, description, frequency, start_date):
        # a hand-made bill already carries this exact descriptor.
        raise HTTPException(
            status_code=409,
            detail="A recurring transaction with this description already exists",
        )
    await session.commit()
    return (
        await session.execute(
            select(RecurringTransaction)
            .options(selectinload(RecurringTransaction.category_lines))
            .where(RecurringTransaction.id == recurring.id)
        )
    ).scalar_one()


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


@router.post(
    "/{recurring_id}/acknowledge-price-change",
    response_model=RecurringTransactionRead,
)
async def acknowledge_price_change(
    recurring_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Dismiss the badge saying this subscription's price moved.

    Only `price_change_acknowledged_at` moves. `previous_amount` and the
    reconciliation event stay: "I have seen this" is not "this did not
    happen", and the history has to keep reading correctly.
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
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recurring transaction not found",
        )
    recurring.price_change_acknowledged_at = datetime.now(timezone.utc)
    await session.commit()
    await session.refresh(recurring)
    return recurring


@router.patch("/{recurring_id}", response_model=RecurringTransactionRead)
async def update_recurring_transaction(
    recurring_id: uuid.UUID,
    data: RecurringTransactionUpdate,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    try:
        recurring = await recurring_transaction_service.update_recurring_transaction(
            session, recurring_id, ctx.workspace.id, data
        )
    except recurring_transaction_service.RecurringConflictError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except (
        MoneyOutOfRange, UnsupportedCurrency, recurring_transaction_service.RecurringDateRangeError
    ) as e:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e))
    if not recurring:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recurring transaction not found")
    return recurring


@router.delete("/{recurring_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_recurring_transaction(
    recurring_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    deleted = await recurring_transaction_service.delete_recurring_transaction(
        session, recurring_id, ctx.workspace.id
    )
    if not deleted:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recurring transaction not found")


@router.post("/generate")
async def generate_recurring_transactions(
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    # The button is an explicit request, so it also covers schedules whose
    # auto-generate toggle is off; the hourly task skips those. It is scoped
    # to the workspace this request was authorized to write to.
    count = await recurring_transaction_service.generate_pending(
        session, ctx.user_id, include_manual=True, workspace_id=ctx.workspace.id
    )
    return {"generated": count}


@router.post("/{recurring_id}/generate", response_model=RecurringGenerateNowRead)
async def generate_recurring_transaction_now(
    recurring_id: uuid.UUID,
    data: RecurringGenerateNow,
    ctx: WorkspaceContext = Depends(current_writable_workspace),
    session: AsyncSession = Depends(get_async_session),
):
    """Generate this bill's next occurrence now, whether or not it came due.

    The body names the occurrence asked for; a bill that moved on since
    answers 409 instead of generating the one after it.
    """
    try:
        result = await recurring_transaction_service.generate_next(
            session, recurring_id, ctx.workspace.id, data.next_occurrence
        )
    except recurring_transaction_service.RecurringNotGeneratableError as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(e))
    except MoneyOutOfRange as e:
        # The row's amount in the primary currency does not fit the column.
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(e))
    if result is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Recurring transaction not found")
    return RecurringGenerateNowRead(
        generated=result.generated,
        linked=result.linked,
        due_date=result.due_date,
        recurring=result.recurring,
    )
