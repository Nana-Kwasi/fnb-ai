"""Record online-vs-authoritative feature path comparisons from live traffic.

Revision ID: 028_feature_shadow_runs
Revises: 027_entity_profiles
Create Date: 2026-07-28

A bench comparison showed the online feature store agreeing with the offline builder on
48/48 features and 100/100 decisions. That is a replay of stored rows at a synthetic "now".
Production differs in ways a replay cannot show: profiles lag behind writes, entities appear
for the first time mid-request, and a refresh can fall behind. This table holds the evidence
from real traffic, so promoting the online path is a decision backed by numbers rather than
by a bench result.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "028_feature_shadow_runs"
down_revision = "027_entity_profiles"
branch_labels = None
depends_on = None

PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    op.create_table(
        "feature_shadow_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True) if is_pg else sa.String(36), primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True) if is_pg else sa.String(36),
                  sa.ForeignKey("tenant_banks.id"), nullable=False),
        sa.Column("transaction_ref", sa.String(255), nullable=True),
        sa.Column("authoritative_score", sa.Float(), nullable=False),
        sa.Column("shadow_score", sa.Float(), nullable=False),
        sa.Column("authoritative_decision", sa.String(32), nullable=False),
        sa.Column("shadow_decision", sa.String(32), nullable=False),
        sa.Column("decisions_agree", sa.Boolean(), nullable=False),
        sa.Column("differing_features", postgresql.JSONB if is_pg else sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_feature_shadow_tenant_time", "feature_shadow_runs", ["tenant_id", "created_at"])
    if is_pg:
        op.execute("SET lock_timeout = '5s'")
        op.execute("ALTER TABLE feature_shadow_runs ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE feature_shadow_runs FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation_feature_shadow_runs ON feature_shadow_runs")
        op.execute(
            "CREATE POLICY tenant_isolation_feature_shadow_runs ON feature_shadow_runs "
            f"FOR ALL TO PUBLIC USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation_feature_shadow_runs ON feature_shadow_runs")
    op.drop_index("ix_feature_shadow_tenant_time", table_name="feature_shadow_runs")
    op.drop_table("feature_shadow_runs")
