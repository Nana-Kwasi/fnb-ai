"""Human-handoff requests from the care assistant.

Revision ID: 038_care_escalations
Revises: 037_behaviour_profile_columns
Create Date: 2026-08-17

"Talk to agent" previously set a flag on the response and told the customer someone would be with
them shortly. Nothing recorded it, so nobody could act on it. This table is where the commitment
lives; see app/models/care_escalation.py for why each column is there.

RLS is applied on creation, as for customer_cards and care_uploads. These rows hold a customer's
own words — often a fraud report — alongside a snapshot of their account context, so they must be
isolated on the same terms as customers and transactions from the moment the table exists.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "038_care_escalations"
down_revision = "037_behaviour_profile_columns"
branch_labels = None
depends_on = None

# Identical to 023_enforce_tenant_rls so every tenant-scoped table shares one predicate.
PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "care_escalations",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("reference_code", sa.String(32), nullable=False),
        sa.Column("session_id", sa.String(255), nullable=False),
        sa.Column(
            "chat_session_id",
            sa.Uuid(),
            sa.ForeignKey("chat_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("customer_external_id", sa.String(255), nullable=True),
        sa.Column(
            "customer_id",
            sa.Uuid(),
            sa.ForeignKey("customers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("status", sa.String(20), nullable=False, server_default="OPEN"),
        sa.Column("priority", sa.String(10), nullable=False, server_default="NORMAL"),
        sa.Column("mode", sa.String(20), nullable=False, server_default="contact_only"),
        sa.Column("reason_intent", sa.String(64), nullable=True),
        sa.Column("trigger_message", sa.Text(), nullable=True),
        sa.Column("channel", sa.String(30), nullable=True),
        # JSONB rather than JSON: the inbox filters and counts over these rows, and an agent
        # console will want to search a transcript eventually.
        sa.Column(
            "transcript",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="[]",
        ),
        sa.Column(
            "context",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default="{}",
        ),
        sa.Column("external_ref", sa.String(128), nullable=True),
        sa.Column("assigned_to", sa.String(255), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("tenant_id", "reference_code", name="uq_care_escalations_tenant_ref"),
    )
    op.create_index(
        "ix_care_escalations_tenant_status",
        "care_escalations",
        ["tenant_id", "status", "created_at"],
    )
    op.create_index(
        "ix_care_escalations_session", "care_escalations", ["tenant_id", "session_id"]
    )

    op.execute("ALTER TABLE care_escalations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE care_escalations FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY care_escalations_tenant_isolation ON care_escalations "
        f"USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS care_escalations_tenant_isolation ON care_escalations")
    op.drop_index("ix_care_escalations_session", table_name="care_escalations")
    op.drop_index("ix_care_escalations_tenant_status", table_name="care_escalations")
    op.drop_table("care_escalations")
