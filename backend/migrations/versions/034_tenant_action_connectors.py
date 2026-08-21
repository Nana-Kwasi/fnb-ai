"""Where to send a customer action so the bank's own system performs it.

Revision ID: 034_tenant_action_connectors
Revises: 033_customer_cards
Create Date: 2026-07-30

The assistant can get a customer's consent to block a card, but only the issuer can block
it. This table holds, per tenant and per capability, the endpoint to call and how to
authenticate — so integrating a bank's card API is configuration, not a release.

Not RLS-forced, unlike customer_cards. This is tenant *configuration*, written and read only
by platform-admin endpoints that already run with app.rls_bypass on, and never reachable from
an end-user-authenticated route. It holds no customer data — and deliberately no credentials
either: secret_env names an environment variable rather than storing the secret.
"""

import sqlalchemy as sa
from alembic import op

revision = "034_tenant_action_connectors"
down_revision = "033_customer_cards"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_action_connectors",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id",
            sa.Uuid(),
            sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("capability", sa.String(40), nullable=False),
        sa.Column("mode", sa.String(10), nullable=False, server_default="mirror"),
        sa.Column("method", sa.String(10), nullable=False, server_default="POST"),
        sa.Column("url_template", sa.String(1000), nullable=False, server_default=""),
        sa.Column("request_template", sa.JSON(), nullable=True),
        sa.Column("static_headers", sa.JSON(), nullable=True),
        sa.Column("auth_type", sa.String(20), nullable=False, server_default="none"),
        sa.Column("auth_header", sa.String(60), nullable=True),
        sa.Column("secret_env", sa.String(120), nullable=True),
        sa.Column("response_status_path", sa.String(200), nullable=True),
        sa.Column("status_value_map", sa.JSON(), nullable=True),
        sa.Column("timeout_ms", sa.Integer(), nullable=False, server_default="6000"),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("verify_tls", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("notes", sa.String(500), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index(
        "idx_tenant_action_connectors_tenant", "tenant_action_connectors", ["tenant_id"]
    )
    op.create_unique_constraint(
        "uq_tenant_action_connectors_tenant_capability",
        "tenant_action_connectors",
        ["tenant_id", "capability"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_tenant_action_connectors_tenant_capability",
        "tenant_action_connectors",
        type_="unique",
    )
    op.drop_index("idx_tenant_action_connectors_tenant", table_name="tenant_action_connectors")
    op.drop_table("tenant_action_connectors")
