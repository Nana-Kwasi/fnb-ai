"""Shared, dated graph snapshots so every worker scores against the same graph.

Revision ID: 024_graph_snapshots
Revises: 023_enforce_tenant_rls
Create Date: 2026-07-27

Background
----------
The account/entity graph behind ``graph_account_risk_score`` was held in a module-level
dict with a one-hour TTL. Every uvicorn worker therefore built and kept its own copy at
whatever moment it first needed one, so two workers could hold different graphs for the
same tenant and the same account could score differently depending on which worker
answered the request — with nothing in the response or the logs to indicate it had
happened. A model-risk reviewer's basic requirement is that a score be reproducible, and
that arrangement could not satisfy it.

This table makes the graph a shared, dated artifact. It is keyed by (tenant, as_of_date):
the window is quantised to a date, so any worker building "2026-07-27" produces an
identical graph regardless of when it builds, and a historical decision can be replayed
against exactly the graph it was made against.

RLS is applied to match every other tenant-scoped table, since a snapshot contains one
tenant's account and device identifiers.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "024_graph_snapshots"
down_revision = "023_enforce_tenant_rls"
branch_labels = None
depends_on = None

PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    json_type = postgresql.JSONB if is_pg else sa.JSON

    op.create_table(
        "graph_snapshots",
        sa.Column("id", postgresql.UUID(as_uuid=True) if is_pg else sa.String(36),
                  primary_key=True),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True) if is_pg else sa.String(36),
                  sa.ForeignKey("tenant_banks.id"), nullable=False),
        sa.Column("as_of_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_days", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("edges", json_type(), nullable=False),
        sa.Column("fraud_nodes", json_type(), nullable=False),
        sa.Column("node_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("edge_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("built_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("now()")),
        sa.UniqueConstraint("tenant_id", "as_of_date", name="uq_graph_snapshot"),
    )
    op.create_index("ix_graph_snapshots_tenant_date", "graph_snapshots",
                    ["tenant_id", "as_of_date"])

    if is_pg:
        # Same lock discipline as 023: fail fast rather than queue behind a long reader.
        op.execute("SET lock_timeout = '5s'")
        op.execute("ALTER TABLE graph_snapshots ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE graph_snapshots FORCE ROW LEVEL SECURITY")
        op.execute("DROP POLICY IF EXISTS tenant_isolation_graph_snapshots ON graph_snapshots")
        op.execute(
            "CREATE POLICY tenant_isolation_graph_snapshots ON graph_snapshots "
            f"FOR ALL TO PUBLIC USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation_graph_snapshots ON graph_snapshots")
    op.drop_index("ix_graph_snapshots_tenant_date", table_name="graph_snapshots")
    op.drop_table("graph_snapshots")
