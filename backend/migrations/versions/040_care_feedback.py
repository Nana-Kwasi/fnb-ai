"""What the customer thought of the conversation.

Revision ID: 040_care_feedback
Revises: 039_customer_push_tokens
Create Date: 2026-08-21

See app/models/care_feedback.py. RLS forced, as for every table that knows which customer said
what.
"""

import sqlalchemy as sa
from alembic import op

revision = "040_care_feedback"
down_revision = "039_customer_push_tokens"
branch_labels = None
depends_on = None

PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "care_feedback",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("customer_external_id", sa.String(255), nullable=True),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id", ondelete="SET NULL"), nullable=True),
        sa.Column("session_id", sa.String(255), nullable=True),
        sa.Column(
            "chat_session_id", sa.Uuid(), sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "escalation_id", sa.Uuid(), sa.ForeignKey("care_escalations.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("agent", sa.String(255), nullable=True),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("comment", sa.Text(), nullable=True),
        sa.Column("source", sa.String(24), nullable=False, server_default="after_chat"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    # Covers the paginated "this bank's feedback, newest first" query; without it every page past
    # the first degrades to a full scan once this table has any size.
    op.create_index("ix_care_feedback_tenant_created", "care_feedback", ["tenant_id", "created_at"])
    op.create_index("ix_care_feedback_escalation", "care_feedback", ["escalation_id"])

    op.execute("ALTER TABLE care_feedback ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE care_feedback FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY care_feedback_tenant_isolation ON care_feedback "
        f"USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS care_feedback_tenant_isolation ON care_feedback")
    op.drop_index("ix_care_feedback_escalation", table_name="care_feedback")
    op.drop_index("ix_care_feedback_tenant_created", table_name="care_feedback")
    op.drop_table("care_feedback")
