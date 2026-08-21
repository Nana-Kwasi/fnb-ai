"""Make tenant row-level security actually enforce.

Revision ID: 023_enforce_tenant_rls
Revises: 022_report_job_cloudinary_urls
Create Date: 2026-07-20

Background
----------
Migration 001 created the isolation policies with ``FOR ALL TO CURRENT_USER``.
CURRENT_USER is resolved when the statement runs, not per-session, so the policies
were permanently bound to whichever role happened to apply the migration — in
practice the superuser that owns the schema. Superusers bypass RLS unconditionally,
and table owners bypass it unless FORCE ROW LEVEL SECURITY is set, so tenant
isolation was inert on every deployment: the policies existed and looked right in
``\\d``, but no query was ever filtered by them.

This migration:
  * rebinds the policies to PUBLIC so they apply to whichever role connects;
  * adds FORCE ROW LEVEL SECURITY so the owning role is subject to them too;
  * guards the ``app.tenant_id`` cast, since an empty string raises 22P02 whereas an
    unset GUC yields NULL (and NULL fails the comparison, so access fails closed);
  * adds an explicit, auditable escape hatch for genuinely cross-tenant work
    (platform-admin endpoints, migrations, offline training) instead of relying on
    the accident of connecting as a superuser.

Fail-closed behaviour: with neither GUC set, every policy predicate evaluates to
NULL and the tables return zero rows.
"""

from alembic import op

revision = "023_enforce_tenant_rls"
down_revision = "022_report_job_cloudinary_urls"
branch_labels = None
depends_on = None

TABLES = ("customers", "transactions", "fraud_scores", "chat_sessions", "knowledge_chunks")

# NULLIF guards the empty string; current_setting(..., true) returns NULL when unset.
PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # SQLite has no RLS; isolation there relies on application filters.

    # ALTER TABLE ... ROW LEVEL SECURITY takes ACCESS EXCLUSIVE. If any long transaction
    # is reading these tables the statement queues -- and once queued it blocks every
    # subsequent query on that table behind it, so a routine deploy can stall the whole
    # API. Fail fast instead and let the operator retry during a quiet window.
    op.execute("SET lock_timeout = '5s'")

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation_{table} ON {table} "
            f"FOR ALL TO PUBLIC USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return

    for table in TABLES:
        op.execute(f"ALTER TABLE {table} NO FORCE ROW LEVEL SECURITY")
        op.execute(f"DROP POLICY IF EXISTS tenant_isolation_{table} ON {table}")
        op.execute(
            f"CREATE POLICY tenant_isolation_{table} ON {table} FOR ALL TO CURRENT_USER "
            f"USING (tenant_id = current_setting('app.tenant_id', true)::uuid)"
        )
