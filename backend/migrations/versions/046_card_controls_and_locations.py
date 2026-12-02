"""Card controls a customer can change, and the places a bank actually has.

Revision ID: 046_card_controls_and_locations
Revises: 045_loans
Create Date: 2026-08-25

Two unrelated gaps, together because each is small.

**Card controls.** `customer_cards` recorded a status and nothing else, so "change my card limits", "can
I use my card abroad" and "why was my card declined" had no data behind them — the assistant
could freeze a card and could not tell you what it was allowed to do. The columns here are the
four switches customers actually ask about: a daily spend limit and the three toggles (online,
international, contactless) that between them explain most declines.

They are a **local mirror, not the authority.** The bank's own system decides what a card may
do; these record what the platform last knew and what the customer asked for, and a live
connector pushes the change. Nullable throughout, because a bank that does not expose limits
must produce "we don't hold that here" rather than a confident zero.

**Locations.** There was no branch or ATM data at all, so "find an ATM near me that takes cash
deposits" could only ever point at the app — which is the answer a customer came to the
assistant to avoid. Coordinates are stored as plain numerics rather than PostGIS: the query is
"nearest few to a point", the row count per bank is in the hundreds, and adding an extension to
a tenant database for a haversine is a dependency nobody needs.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "046_card_controls_and_locations"
down_revision = "045_loans"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for col in (
        sa.Column("daily_limit", sa.Numeric(18, 2), nullable=True),
        sa.Column("limit_currency", sa.String(3), nullable=True),
        sa.Column("online_enabled", sa.Boolean(), nullable=True),
        sa.Column("international_enabled", sa.Boolean(), nullable=True),
        sa.Column("contactless_enabled", sa.Boolean(), nullable=True),
        sa.Column("controls_synced_at", sa.DateTime(timezone=True), nullable=True),
    ):
        op.add_column("customer_cards", col)

    op.create_table(
        "bank_locations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False),
        #: "branch" or "atm". A branch with an ATM in the wall is two rows, because a customer
        #: asking for an ATM at 11pm does not want to be sent to a branch that shuts at four.
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("city", sa.String(120), nullable=True),
        sa.Column("region", sa.String(120), nullable=True),
        sa.Column("country_code", sa.String(2), nullable=True),
        sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
        #: What you can actually do there — cash deposit, forex, account opening. This is the
        #: half of the question that a map application cannot answer.
        sa.Column("services", postgresql.JSONB(), nullable=True),
        sa.Column("opening_hours", sa.Text(), nullable=True),
        sa.Column("phone", sa.String(40), nullable=True),
        sa.Column("is_24h", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_bank_locations_tenant_kind", "bank_locations", ["tenant_id", "kind"])
    op.create_index("ix_bank_locations_city", "bank_locations", ["tenant_id", "city"])

    op.execute("ALTER TABLE bank_locations ENABLE ROW LEVEL SECURITY")
    # FORCE so the table owner is constrained too — without it a superuser-owned connection
    # silently sees every tenant, which never shows up in testing and always in production.
    op.execute("ALTER TABLE bank_locations FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY bank_locations_tenant_isolation ON bank_locations
        USING (
            current_setting('app.rls_bypass', true) = 'on'
            OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS bank_locations_tenant_isolation ON bank_locations")
    op.drop_index("ix_bank_locations_city", table_name="bank_locations")
    op.drop_index("ix_bank_locations_tenant_kind", table_name="bank_locations")
    op.drop_table("bank_locations")
    for name in ("controls_synced_at", "contactless_enabled", "international_enabled",
                 "online_enabled", "limit_currency", "daily_limit"):
        op.drop_column("customer_cards", name)
