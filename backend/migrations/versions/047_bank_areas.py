"""The neighbourhoods a bank covers, so a customer can say where they actually are.

Revision ID: 047_bank_areas
Revises: 046_card_controls_and_locations
Create Date: 2026-08-26

Location search matched the customer's words literally against each branch row — city, region,
address, name. A customer in **Pokuase** got nothing, because Pokuase appears in none of those
fields, and the reply read as the bank claiming Pokuase is not in Accra. It is. So is Kaneshie.
People say where they are by neighbourhood; banks record where they are by street address, and
nothing joined the two.

Two ways to close that. Geocoding the typed place means an external call on every message, with
the cost and privacy questions that carries. This is the other: the bank lists the areas it
serves, which is something it already knows and can correct itself.

``centroid`` is the reason this is worth a table rather than a lookup dictionary. An area with
coordinates turns "I'm in Pokuase" into a real distance calculation against every branch —
genuinely nearest-first, with no geocoder and nothing sent anywhere. An area without them still
resolves to its city, which is enough to stop the dead end. Both are useful; one is better.

Aliases exist because one place has many spellings. Accra Central is Accra Central, Adabraka to
some, "town" to plenty of people. A bank types the ones its customers use.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "047_bank_areas"
down_revision = "046_card_controls_and_locations"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "bank_areas",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        #: Which of the bank's own `bank_locations.city` values this area belongs to. The join
        #: is on the city string rather than a foreign key: a bank edits its branch list and its
        #: area list separately, and a hard reference would make deleting the last branch in a
        #: city fail rather than simply leave the area unmatched.
        sa.Column("city", sa.String(120), nullable=False),
        sa.Column("region", sa.String(120), nullable=True),
        sa.Column("country_code", sa.String(2), nullable=True),
        #: Roughly the middle of the area. Optional — with it, "I'm in Pokuase" ranks every
        #: branch by real distance; without it, the search falls back to the city.
        sa.Column("latitude", sa.Numeric(9, 6), nullable=True),
        sa.Column("longitude", sa.Numeric(9, 6), nullable=True),
        #: Other spellings customers use for the same place.
        sa.Column("aliases", postgresql.JSONB(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_bank_areas_tenant", "bank_areas", ["tenant_id", "city"])
    op.create_index("ix_bank_areas_name", "bank_areas", ["tenant_id", "name"], unique=True)

    op.execute("ALTER TABLE bank_areas ENABLE ROW LEVEL SECURITY")
    # FORCE so the table owner is constrained too — without it a superuser-owned connection
    # silently sees every tenant, which never shows up in testing and always in production.
    op.execute("ALTER TABLE bank_areas FORCE ROW LEVEL SECURITY")
    op.execute(
        """
        CREATE POLICY bank_areas_tenant_isolation ON bank_areas
        USING (
            current_setting('app.rls_bypass', true) = 'on'
            OR tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid
        )
        """
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS bank_areas_tenant_isolation ON bank_areas")
    op.drop_index("ix_bank_areas_name", table_name="bank_areas")
    op.drop_index("ix_bank_areas_tenant", table_name="bank_areas")
    op.drop_table("bank_areas")
