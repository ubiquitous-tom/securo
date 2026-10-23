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

revision = "098"
down_revision = "097"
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

_NEW_COLUMN_NAMES = (
    "is_subscription",
    "detected",
    "include_in_forecast",
    "last_price_change_at",
    "price_change_acknowledged_at",
    "previous_amount",
)


def _new_columns() -> tuple[sa.Column, ...]:
    """Fresh `Column` objects per call.

    A `Column` is bound to a table the moment `add_column` uses it, so a
    module-level tuple would break the second `upgrade()` in an
    upgrade/downgrade/upgrade round trip within one process.
    """
    return (
        sa.Column(
            "is_subscription", sa.Boolean(), nullable=False, server_default="false"
        ),
        sa.Column("detected", sa.Boolean(), nullable=False, server_default="false"),
        sa.Column(
            "include_in_forecast", sa.Boolean(), nullable=False, server_default="true"
        ),
        sa.Column("last_price_change_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "price_change_acknowledged_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column("previous_amount", sa.Numeric(precision=15, scale=2), nullable=True),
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
        sa.Column("status", sa.String(12), nullable=False, server_default="pending"),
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

    for column in _new_columns():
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
    for name in reversed(_NEW_COLUMN_NAMES):
        op.drop_column("recurring_transactions", name)
    op.drop_table("subscription_candidate_transactions")
    op.drop_index("ix_subscription_candidates_queue", "subscription_candidates")
    op.drop_index("ix_subscription_candidates_workspace_id", "subscription_candidates")
    op.drop_table("subscription_candidates")
