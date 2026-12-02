"""Who at the bank owns each product, and the appointments the assistant books with them.

Revision ID: 042_product_specialists
Revises: 041_escalation_queue
Create Date: 2026-08-23

The assistant could describe a mortgage and then had nowhere to send the customer — it ended
every product conversation with "visit the app or call us", which is the moment a bank loses
the lead it just generated. This is the other half: a directory of who handles what, so the
assistant can book the customer in with a named person and tell them who to expect.

Two tables because they answer different questions and change at different rates. The
directory is configuration a bank edits a few times a year; a booking is a record of something
that happened to one customer at one moment, and must survive the specialist leaving.

`product_key` is deliberately the care intent id (MORTGAGE, INVESTMENTS, LOAN_APPLICATION …)
rather than a free-text product name. That is what makes the directory line up with what the
assistant was actually trained to recognise: if the bot can route a question to MORTGAGE, the
same key finds the person who handles it. A free-text column would drift the moment somebody
typed "Mortgages" with an s, and nothing would ever match.

RLS is enabled and FORCED on both, like customer_cards and care_escalations. A specialist's
work email and a customer's appointment are both tenant data, and the app role is NOBYPASSRLS.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "042_product_specialists"
down_revision = "041_escalation_queue"
branch_labels = None
depends_on = None


def _uuid():
    return postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    op.create_table(
        "product_specialists",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column(
            "tenant_id", _uuid(),
            sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        # The care intent id. See the module docstring for why this is not a product name.
        sa.Column("product_key", sa.String(64), nullable=False),
        sa.Column("full_name", sa.String(160), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("job_title", sa.String(160), nullable=True),
        sa.Column("phone", sa.String(40), nullable=True),
        # Where a physical meeting would happen. Told to the customer only when they choose
        # in-person, so an online booking never sends someone to a branch.
        sa.Column("office_location", sa.String(240), nullable=True),
        # Several people can cover one product; the assistant books the first active one by
        # rank. A bank with one adviser leaves this alone.
        sa.Column("priority", sa.Integer, nullable=False, server_default="100"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index(
        "ix_product_specialists_lookup",
        "product_specialists",
        ["tenant_id", "product_key", "is_active", "priority"],
    )

    op.create_table(
        "advisor_bookings",
        sa.Column("id", _uuid(), primary_key=True),
        sa.Column(
            "tenant_id", _uuid(),
            sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"),
            nullable=False, index=True,
        ),
        # Quoted to the customer and to the specialist, so both sides can refer to the same
        # appointment without either quoting a UUID down a phone.
        sa.Column("reference_code", sa.String(32), nullable=False),
        sa.Column("customer_external_id", sa.String(255), nullable=False),
        sa.Column("customer_name", sa.String(200), nullable=True),
        sa.Column("customer_email", sa.String(320), nullable=True),
        sa.Column("customer_phone", sa.String(40), nullable=True),
        sa.Column("product_key", sa.String(64), nullable=False),
        # Kept nullable and ON DELETE SET NULL: a booking is a record of what happened, and
        # removing someone from the directory must not erase the appointments they were sent.
        sa.Column(
            "specialist_id", _uuid(),
            sa.ForeignKey("product_specialists.id", ondelete="SET NULL"),
            nullable=True,
        ),
        # Denormalised so the record still reads correctly after the row above is gone.
        sa.Column("specialist_name", sa.String(160), nullable=True),
        sa.Column("specialist_email", sa.String(320), nullable=True),
        sa.Column("preferred_at", sa.DateTime(timezone=True), nullable=True),
        # What the customer actually typed. Kept verbatim because "Friday afternoon" is a real
        # answer that no parser should be trusted to turn into a timestamp silently.
        sa.Column("preferred_at_text", sa.String(200), nullable=True),
        # online | in_person
        sa.Column("meeting_mode", sa.String(20), nullable=False, server_default="online"),
        sa.Column("session_id", sa.String(255), nullable=True),
        sa.Column("customer_note", sa.Text, nullable=True),
        # requested | notified | failed | cancelled | completed
        sa.Column("status", sa.String(20), nullable=False, server_default="requested"),
        # Why the email did not go, in the customer's terms. The assistant must not claim a
        # booking is made when nobody was told about it.
        sa.Column("delivery_detail", sa.String(500), nullable=True),
        sa.Column("notified_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_advisor_bookings_tenant_created", "advisor_bookings", ["tenant_id", "created_at"])
    op.create_index("ix_advisor_bookings_reference", "advisor_bookings", ["tenant_id", "reference_code"], unique=True)

    for table in ("product_specialists", "advisor_bookings"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        # FORCE so the table owner is constrained too — without it a superuser-owned
        # connection silently sees every tenant, which is exactly the case that never shows up
        # in testing and always shows up in production.
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"""
            CREATE POLICY {table}_tenant_isolation ON {table}
            USING (
                current_setting('app.rls_bypass', true) = 'on'
                OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
            )
            """
        )


def downgrade() -> None:
    for table in ("advisor_bookings", "product_specialists"):
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
    op.drop_index("ix_advisor_bookings_reference", table_name="advisor_bookings")
    op.drop_index("ix_advisor_bookings_tenant_created", table_name="advisor_bookings")
    op.drop_table("advisor_bookings")
    op.drop_index("ix_product_specialists_lookup", table_name="product_specialists")
    op.drop_table("product_specialists")
