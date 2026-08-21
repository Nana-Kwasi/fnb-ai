"""Customer chat attachments, stored in the database when object storage is not configured.

Revision ID: 036_care_uploads
Revises: 035_connector_response_map
Create Date: 2026-07-30

Without Cloudinary credentials the upload endpoint could only return 503, so the feature was
dead on every machine that did not have production keys. This gives it somewhere to go.

RLS is applied on creation, as for customer_cards. These rows hold a customer's own documents
— receipts, screenshots of scam messages — reachable from an end-user-authenticated endpoint,
so they must be isolated on the same terms as customers and transactions from the moment the
table exists.
"""

import sqlalchemy as sa
from alembic import op

revision = "036_care_uploads"
down_revision = "035_connector_response_map"
branch_labels = None
depends_on = None

# Identical to 023_enforce_tenant_rls so every tenant-scoped table shares one predicate.
PREDICATE = (
    "tenant_id = NULLIF(current_setting('app.tenant_id', true), '')::uuid "
    "OR COALESCE(current_setting('app.rls_bypass', true), '') = 'on'"
)


def upgrade() -> None:
    op.create_table(
        "care_uploads",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "tenant_id", sa.Uuid(), sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("customer_external_id", sa.String(255), nullable=False),
        sa.Column("session_id", sa.String(255), nullable=True),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("content_type", sa.String(100), nullable=True),
        sa.Column("size_bytes", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("idx_care_uploads_tenant_customer", "care_uploads", ["tenant_id", "customer_external_id"])
    op.create_index("idx_care_uploads_session", "care_uploads", ["tenant_id", "session_id"])

    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return  # SQLite has no RLS; isolation there relies on application filters.

    op.execute("SET lock_timeout = '5s'")
    op.execute("ALTER TABLE care_uploads ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE care_uploads FORCE ROW LEVEL SECURITY")
    op.execute("DROP POLICY IF EXISTS tenant_isolation_care_uploads ON care_uploads")
    op.execute(
        "CREATE POLICY tenant_isolation_care_uploads ON care_uploads "
        f"FOR ALL TO PUBLIC USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP POLICY IF EXISTS tenant_isolation_care_uploads ON care_uploads")
    op.drop_index("idx_care_uploads_session", table_name="care_uploads")
    op.drop_index("idx_care_uploads_tenant_customer", table_name="care_uploads")
    op.drop_table("care_uploads")
