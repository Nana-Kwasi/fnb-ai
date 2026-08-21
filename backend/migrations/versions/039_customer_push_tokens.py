"""Where to reach a customer when the app is closed.

Revision ID: 039_customer_push_tokens
Revises: 038_care_escalations
Create Date: 2026-08-18

Closes the two gaps that share one cause: an agent can reply to a handoff and the customer does not
find out until they reopen the chat, and the fraud engine can hold a payment with no way to ask
"was this you?". See app/models/push_token.py.

RLS on creation, as for care_escalations and customer_cards: this table links a customer to a
device, which is exactly the kind of fact tenant isolation exists to protect.
"""

import sqlalchemy as sa
from alembic import op

revision = "039_customer_push_tokens"
down_revision = "038_care_escalations"
branch_labels = None
depends_on = None

PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "customer_push_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("customer_external_id", sa.String(255), nullable=False),
        sa.Column("token", sa.String(512), nullable=False),
        sa.Column("platform", sa.String(16), nullable=False),
        sa.Column("app_version", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("disabled_reason", sa.String(64), nullable=True),
        sa.UniqueConstraint("token", name="uq_customer_push_tokens_token"),
    )
    op.create_index(
        "ix_customer_push_tokens_customer",
        "customer_push_tokens",
        ["tenant_id", "customer_external_id"],
    )
    op.execute("ALTER TABLE customer_push_tokens ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE customer_push_tokens FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY customer_push_tokens_tenant_isolation ON customer_push_tokens "
        f"USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS customer_push_tokens_tenant_isolation ON customer_push_tokens")
    op.drop_index("ix_customer_push_tokens_customer", table_name="customer_push_tokens")
    op.drop_table("customer_push_tokens")
