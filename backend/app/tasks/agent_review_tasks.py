"""Daily review: file recurring known payees, ask about brand-new ones.

The two halves have different risk profiles, so they use different
mechanisms:
  - A payee that's been categorized by hand at least once before gets a rule
    created and backfilled — plain deterministic code (same path
    `scripts/add_categorization_rules.py` uses), no LLM in the loop for
    something a SELECT already answers correctly.
  - A payee with zero categorization history gets summarized by the agent
    into a conversation for a person to read. The agent has no path to
    silently apply a category here even if it tried: Securo's MCP `propose_*`
    tools only execute when the caller is an *external* MCP client that
    explicitly sets `apply=true` (see `mcp_server/tools/proposals._can_apply`)
    — this task runs through the same internal executor the chat UI uses,
    so every proposal it could make would come back as a preview anyway.
"""
from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.agents.config import get_agent_settings
from app.agents.models.agent import Agent
from app.agents.runtime.executor import AgentExecutor
from app.agents.schemas.agent import AgentCreate
from app.agents.services import agent_service, conversation_service
from app.core.config import get_settings
from app.core.row_security import workspace_makers
from app.models.transaction import Transaction
from app.models.workspace import Workspace, WorkspaceMember
from app.schemas.rule import RuleAction, RuleCondition, RuleCreate
from app.services.rule_service import DuplicateRuleError, apply_single_rule, create_rule
from app.worker import celery_app

logger = logging.getLogger(__name__)

_REVIEW_AGENT_NAME = "Daily Categorization Review"
# (server, tool_name) — read-only tools only. The agent's job here is to
# summarize, never to write; see the module docstring for why a write
# attempt would be a no-op anyway.
_REVIEW_AGENT_TOOLS = [
    ("securo", "list_transactions"),
    ("securo", "list_rules"),
    ("securo", "list_categories"),
]


@celery_app.task(name="app.tasks.agent_review_tasks.daily_transaction_review")
def daily_transaction_review() -> dict:
    return asyncio.run(_run())


async def _run() -> dict:
    engine = create_async_engine(get_settings().database_url, poolclass=NullPool)
    session_maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        makers = await workspace_makers(session_maker)
        total_rules = 0
        total_unknown = 0
        for maker in makers:
            async with maker() as session:
                workspace = (await session.execute(select(Workspace))).scalars().first()
                if workspace is None:
                    continue
                member = (
                    await session.execute(
                        select(WorkspaceMember).where(WorkspaceMember.workspace_id == workspace.id)
                    )
                ).scalars().first()

                uncategorized = (
                    await session.execute(
                        select(Transaction).where(
                            Transaction.workspace_id == workspace.id,
                            Transaction.category_id.is_(None),
                        )
                    )
                ).scalars().all()

                rules_created, unknown = await _file_known_payees(session, workspace.id, uncategorized)

                if unknown and member is not None and get_agent_settings().enabled:
                    try:
                        await _post_review_summary(session, workspace.id, member.user_id, unknown)
                    except Exception:
                        logger.exception("daily categorization review: agent summary failed")

                total_rules += rules_created
                total_unknown += len(unknown)

        logger.info(
            "Daily categorization review: %d rule(s) created, %d transaction(s) need manual review",
            total_rules,
            total_unknown,
        )
        return {"rules_created": total_rules, "needs_review": total_unknown}
    finally:
        await engine.dispose()


async def _file_known_payees(
    session: AsyncSession, workspace_id, uncategorized: list[Transaction]
) -> tuple[int, list[Transaction]]:
    unknown: list[Transaction] = []
    rules_created = 0
    handled_payees: set[str] = set()

    for txn in uncategorized:
        payee = (txn.payee or "").strip()
        if not payee or payee in handled_payees:
            if not payee:
                unknown.append(txn)
            continue

        prior_category_id = (
            await session.execute(
                select(Transaction.category_id)
                .where(
                    Transaction.workspace_id == workspace_id,
                    Transaction.payee == payee,
                    Transaction.category_id.is_not(None),
                )
                .order_by(Transaction.date.desc())
                .limit(1)
            )
        ).scalars().first()

        if prior_category_id is None:
            unknown.append(txn)
            continue

        handled_payees.add(payee)
        rule_data = RuleCreate(
            name=payee,
            conditions_op="or",
            conditions=[RuleCondition(field="payee", op="equals", value=payee)],
            actions=[RuleAction(op="set_category", value=str(prior_category_id))],
            apply_to_existing=False,
        )
        try:
            rule = await create_rule(session, workspace_id, txn.user_id, rule_data)
        except DuplicateRuleError:
            continue
        await apply_single_rule(session, workspace_id, rule, overwrite_existing_categories=False)
        await session.commit()
        rules_created += 1

    return rules_created, unknown


async def _post_review_summary(
    session: AsyncSession, workspace_id, user_id, unknown: list[Transaction]
) -> None:
    agent = await _get_or_create_review_agent(session, workspace_id, user_id)
    conv = await conversation_service.create_conversation(
        session,
        workspace_id=workspace_id,
        user_id=user_id,
        agent_id=agent.id,
        channel="scheduled",
        title="Daily categorization review",
    )
    lines = "\n".join(
        f"- {t.date} | {t.payee or t.description} | ${t.amount}" for t in unknown[:30]
    )
    prompt = (
        "None of these transactions' payees have any prior categorization "
        "history, so nothing was auto-filed. Use list_categories and "
        "list_rules to see what already exists, then group these by likely "
        "category and flag anything that looks unusual. This is a summary "
        "for a person to read — do not call any write or propose_* tool, "
        "and do not claim anything was categorized.\n\n" + lines
    )
    executor = AgentExecutor()
    async for _event in executor.run(
        session=session,
        agent=agent,
        user_id=user_id,
        workspace_id=workspace_id,
        conversation_id=conv.id,
        user_message=prompt,
        channel="scheduled",
    ):
        pass


async def _get_or_create_review_agent(session: AsyncSession, workspace_id, user_id) -> Agent:
    existing = (
        await session.execute(
            select(Agent).where(Agent.workspace_id == workspace_id, Agent.name == _REVIEW_AGENT_NAME)
        )
    ).scalars().first()
    if existing is not None:
        return existing

    agent = await agent_service.create_agent(
        session,
        workspace_id,
        user_id,
        AgentCreate(
            name=_REVIEW_AGENT_NAME,
            description="Summarizes uncategorized transactions whose payee has no prior category.",
            system_prompt=(
                "You review a personal ledger's uncategorized transactions. "
                "You only ever summarize and suggest categories in plain "
                "language — you never call a write or propose_* tool."
            ),
        ),
    )
    await agent_service.replace_tool_enablement(
        session, agent.id, [(server, name, True) for server, name in _REVIEW_AGENT_TOOLS]
    )
    return agent
