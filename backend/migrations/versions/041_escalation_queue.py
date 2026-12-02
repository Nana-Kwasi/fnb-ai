"""Which desk owns an escalation: general care, or fraud.

Revision ID: 041_escalation_queue
Revises: 040_care_feedback
Create Date: 2026-08-21

Fraud is a different team with different authority from customer care — an analyst can freeze an
account and reverse a payment; a care agent explains a charge and apologises. Before this, both
kinds of case landed in one inbox, which means either the fraud team reads through balance
questions to find the one that matters, or a suspected-fraud case sits behind them.

Added as a column on the existing table rather than a second table: the take / reply / resolve /
hand-back machinery, the RLS policy and the customer's side of the conversation are all identical
and only the audience differs. A parallel table would have meant maintaining two copies of all of
it and keeping them in step.

Backfill is the server default. Every case written before the fraud desk existed keeps appearing
where its agents already look, which is what "care" means here.
"""

import sqlalchemy as sa
from alembic import op

revision = "041_escalation_queue"
down_revision = "040_care_feedback"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "care_escalations",
        sa.Column(
            "queue",
            sa.String(16),
            nullable=False,
            server_default="care",
        ),
    )
    # Every screen reads "this bank's cases, on this desk, in this state, newest first", so the
    # index covers the whole filter rather than leaving the sort to a scan as the table grows.
    op.create_index(
        "ix_care_escalations_tenant_queue_status",
        "care_escalations",
        ["tenant_id", "queue", "status", "created_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_care_escalations_tenant_queue_status", table_name="care_escalations")
    op.drop_column("care_escalations", "queue")
