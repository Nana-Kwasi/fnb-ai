"""Customer payment cards, so the care assistant can act and not only advise.

Revision ID: 033_customer_cards
Revises: 032_index_merchant_entity
Create Date: 2026-07-30

The assistant previously answered "block my card" with a canned instruction to call the
branch. To actually block a card it needs a card to block. This table holds the masked
card state the assistant may read and change; no PAN is stored.

Tenant row-level security is applied here on creation rather than in a later migration.
``customer_cards`` is customer-identifying data reachable from an end-user-authenticated
endpoint, so it must be isolated on the same terms as ``customers`` and ``transactions``
(see 023_enforce_tenant_rls) from the moment it exists — a table that is RLS-exempt for
even one release is a cross-tenant read waiting to happen.
"""

import sqlalchemy as sa
from alembic import op

revision = "033_customer_cards"
down_revision = "032_index_merchant_entity"
branch_labels = None
depends_on = None

# Kept identical to 023_enforce_tenant_rls so all tenant tables share one predicate.
PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "customer_cards",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id"), nullable=False),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("external_card_id", sa.String(255), nullable=False),
        sa.Column("last4", sa.String(4), nullable=True),
        sa.Column("brand", sa.String(30), nullable=True),
        sa.Column("card_type", sa.String(20), nullable=False, server_default="DEBIT"),
        sa.Column("label", sa.String(60), nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default="ACTIVE"),
        sa.Column("status_reason", sa.String(255), nullable=True),
        sa.Column("status_actor", sa.String(30), nullable=True),
        sa.Column("status_changed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("metadata", sa.JSON(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("idx_customer_cards_tenant_customer", "customer_cards", ["tenant_id", "customer_id"])
    op.create_index(
        "uq_customer_cards_tenant_external", "customer_cards", ["tenant_id", "external_card_id"], unique=True
    )

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # SQLite has no RLS; isolation there relies on application filters.

    op.execute("SET lock_timeout = '5s'")
    op.execute("ALTER TABLE customer_cards ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE customer_cards FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS tenant_isolation_customer_cards ON customer_cards")
    op.execute(
        "CREATE POLICY tenant_isolation_customer_cards ON customer_cards "
        f"FOR ALL TO PUBLIC USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation_customer_cards ON customer_cards")
    op.drop_index("uq_customer_cards_tenant_external", table_name="customer_cards")
    op.drop_index("idx_customer_cards_tenant_customer", table_name="customer_cards")
    op.drop_table("customer_cards")
