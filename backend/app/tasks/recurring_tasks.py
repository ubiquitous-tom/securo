import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine, async_sessionmaker

from app.core.app_clock import get_timezone, use_resolved_timezone
from app.worker import celery_app
from app.core.config import get_settings
from app.models.user import User
from app.models.workspace import Workspace
from app.services import recurring_transaction_service
from app.services import subscription_detection_service as detection

logger = logging.getLogger(__name__)


def _make_session_maker():
    """Create a fresh engine+session for the Celery worker event loop."""
    settings = get_settings()
    engine = create_async_engine(settings.database_url)
    return engine, async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


async def _generate_all() -> int:
    """Generate pending recurring transactions for all users."""
    engine, session_maker = _make_session_maker()
    try:
        total = 0

        async with session_maker() as session:
            operation_timezone = await get_timezone(session, fresh=True)
            result = await session.execute(select(User.id))
            user_ids = [row[0] for row in result.all()]

        with use_resolved_timezone(operation_timezone):
            for user_id in user_ids:
                try:
                    async with session_maker() as session:
                        count = await recurring_transaction_service.generate_pending(session, user_id)
                        if count:
                            logger.info("Generated %d recurring transactions for user %s", count, user_id)
                            total += count
                except Exception:
                    logger.exception("Failed to generate recurring transactions for user %s", user_id)

    finally:
        await engine.dispose()
    return total


@celery_app.task(name="app.tasks.recurring_tasks.generate_all_recurring")
def generate_all_recurring() -> dict:
    """Celery task: generate pending recurring transactions for all users."""
    total = asyncio.run(_generate_all())
    logger.info("Recurring generation complete: %d transactions created", total)
    return {"generated": total}


async def _detect_all() -> dict[str, int]:
    """Refresh every workspace's subscription candidate queue.

    Safe to repeat: `detect` upserts by (merchant_key, currency) and leaves any
    candidate the person already answered alone, so a scan that finds nothing
    new is a no-op rather than a fresh round of the same questions.
    """
    engine, session_maker = _make_session_maker()
    totals = {"created": 0, "updated": 0, "skipped": 0}
    try:
        async with session_maker() as session:
            workspace_ids = [
                row[0] for row in (await session.execute(select(Workspace.id))).all()
            ]

        for workspace_id in workspace_ids:
            try:
                async with session_maker() as session:
                    counts = await detection.detect(session, workspace_id)
                    await session.commit()
                for key in totals:
                    totals[key] += counts[key]
            except Exception:
                # One bad workspace must not stop the rest, same as generation.
                logger.exception("Subscription detection failed for %s", workspace_id)
    finally:
        await engine.dispose()
    return totals


@celery_app.task(name="app.tasks.recurring_tasks.detect_all_subscriptions")
def detect_all_subscriptions() -> dict:
    """Celery task: scan every workspace's history for undeclared subscriptions."""
    totals = asyncio.run(_detect_all())
    logger.info("Subscription detection complete: %s", totals)
    return totals
