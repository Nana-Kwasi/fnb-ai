"""Online feature store: precomputed entity profiles for serving.

Revision ID: 027_entity_profiles
Revises: 026_alert_disposition
Create Date: 2026-07-28

Background
----------
Scoring a transaction meant running 17 sequential aggregate queries over transaction
history — measured at 361 ms p50 and 514 ms p95, with the model itself taking 7 ms. 98% of
the latency was feature computation, and no amount of tuning fixes it: the design asks the
database to re-derive a customer's 30-day history on every authorisation.

This table is the online half of a dual-path feature store. Profiles are computed in bulk
ahead of time — one grouped query per entity type covers every entity — and serving reads
them back in a single indexed lookup.

The offline path is deliberately unchanged. ``build_feature_vector`` stays exactly as it is
for training, because it is point-in-time correct and that property took real work to
establish. Training reads history as of each transaction's own timestamp; serving reads
current state. Same features, two access paths, which is the standard shape and the only one
that keeps both correctness and latency.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "027_entity_profiles"
down_revision = "026_alert_disposition"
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
        "entity_profiles",
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True) if is_pg else sa.String(36),
                  sa.ForeignKey("tenant_banks.id"), primary_key=True),
        # customer | device | ip | merchant | fingerprint
        sa.Column("entity_type", sa.String(20), primary_key=True),
        sa.Column("entity_key", sa.String(255), primary_key=True),
        sa.Column("profile", postgresql.JSONB if is_pg else sa.JSON, nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
    )
    # Serving fetches every entity for one transaction in a single round trip, so the index
    # has to cover (tenant, type, key) as a set membership lookup.
    op.create_index("ix_entity_profiles_lookup", "entity_profiles",
                    ["tenant_id", "entity_type", "entity_key"])

    if is_pg:
        op.execute("SET lock_timeout = '5s'")
        op.execute("ALTER TABLE entity_profiles ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE entity_profiles FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation_entity_profiles ON entity_profiles")
        op.execute(
            "CREATE POLICY tenant_isolation_entity_profiles ON entity_profiles "
            f"FOR ALL TO PUBLIC USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation_entity_profiles ON entity_profiles")
    op.drop_index("ix_entity_profiles_lookup", table_name="entity_profiles")
    op.drop_table("entity_profiles")
