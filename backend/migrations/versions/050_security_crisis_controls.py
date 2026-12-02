"""Crisis controls and admin-console hardening.

* account_lockdowns, tenant_emergency_states, security_change_requests (see
  app/models/security_controls.py).
* platform_users: brute-force lock, TOTP second factor, session revocation.
"""
import sqlalchemy as sa
from alembic import op

revision = "050_security_crisis_controls"
down_revision = "049_entity_profiles_churn"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "account_lockdowns",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id"), nullable=False),
        sa.Column("customer_id", sa.Uuid(), sa.ForeignKey("customers.id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ACTIVE"),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("locked_by", sa.String(255)),
        sa.Column("locked_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_by", sa.String(255)),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("cooldown_until", sa.DateTime(timezone=True)),
        sa.Column("mode", sa.String(16), nullable=False, server_default="enforce"),
        sa.Column("evidence", sa.JSON()),
    )
    op.create_index("ix_account_lockdowns_tenant_id", "account_lockdowns", ["tenant_id"])
    op.create_index("ix_account_lockdowns_customer_id", "account_lockdowns", ["customer_id"])
    # At most one active lock per customer, enforced by the database rather than by hope.
    op.create_index(
        "uq_account_lockdowns_active",
        "account_lockdowns",
        ["tenant_id", "customer_id"],
        unique=True,
        postgresql_where=sa.text("status = 'ACTIVE'"),
    )

    op.create_table(
        "tenant_emergency_states",
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id"), primary_key=True),
        sa.Column("level", sa.String(16), nullable=False, server_default="NORMAL"),
        sa.Column("reason", sa.Text()),
        sa.Column("set_by", sa.String(255)),
        sa.Column("set_at", sa.DateTime(timezone=True)),
        sa.Column("auto", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("evidence", sa.JSON()),
        sa.Column("streak", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("auto_mode", sa.String(16), nullable=False, server_default="enforce"),
        sa.Column("last_evaluated_at", sa.DateTime(timezone=True)),
    )

    op.create_table(
        "security_change_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id"), nullable=False),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("requested_by", sa.String(255), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(255)),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_security_change_requests_tenant_id", "security_change_requests", ["tenant_id"])

    op.add_column("platform_users", sa.Column("failed_login_count", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("platform_users", sa.Column("locked_until", sa.DateTime(timezone=True)))
    op.add_column("platform_users", sa.Column("mfa_secret_encrypted", sa.String(512)))
    op.add_column("platform_users", sa.Column("mfa_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("platform_users", sa.Column("sessions_valid_after", sa.DateTime(timezone=True)))


def downgrade() -> None:
    for col in ("sessions_valid_after", "mfa_enabled", "mfa_secret_encrypted", "locked_until", "failed_login_count"):
        op.drop_column("platform_users", col)
    op.drop_table("security_change_requests")
    op.drop_table("tenant_emergency_states")
    op.drop_table("account_lockdowns")
