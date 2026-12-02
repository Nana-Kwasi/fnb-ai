"""What the bank lends, and what a customer has asked for.

Revision ID: 045_loans
Revises: 044_transaction_direction
Create Date: 2026-08-25

There was no loan data model at all. The assistant could quote the bank's published loan page
from the knowledge base and then stop, so "can I get a GHS 20,000 loan?" — a question with a
real answer — got a paragraph of marketing copy.

Two tables, because they answer different questions and change at completely different rates.

``loan_products`` is configuration: what the bank lends, on what terms, to whom. A bank edits it
when it changes its range, which is rarely. Every threshold that decides an answer lives here
rather than in code, because the alternative is a platform whose lending rules are whatever the
first tenant's happened to be.

``loan_applications`` is a record of something that happened to one customer at one moment, and
has to survive the product being retired or repriced. So the terms that were quoted are copied
onto the row — amount, term, rate, and the estimated repayment the customer was shown. A
customer who comes back in six months must be told what they were actually quoted, not what the
product costs today.

What this deliberately does not model
-------------------------------------
It does not decide anything. There is no "approved" the platform can write on its own: an
application is recorded, handed to the bank's people, and its status reflects what *they*
decided. The assistant checks the criteria it can actually verify and says plainly which ones it
cannot — it has no income data, so it cannot assess affordability, and pretending otherwise
would be a credit decision made by a chatbot.

Loans a customer already holds are not here either. Those live in the bank's core system and
reach us through a connector like balances do; a second copy in this database would be a
balance that goes stale and gets quoted at somebody.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "045_loans"
down_revision = "044_transaction_direction"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "loan_products",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False),
        #: Stable machine key the assistant routes to, e.g. PERSONAL_LOAN.
        sa.Column("product_key", sa.String(64), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("currency", sa.String(3), nullable=False, server_default="GHS"),
        sa.Column("min_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("max_amount", sa.Numeric(18, 2), nullable=True),
        sa.Column("min_term_months", sa.Integer(), nullable=True),
        sa.Column("max_term_months", sa.Integer(), nullable=True),
        #: Nominal annual rate as a percentage, e.g. 28.5. Nullable because some banks quote
        #: only on application, and a made-up rate is worse than "ask us".
        sa.Column("annual_rate_pct", sa.Numeric(6, 3), nullable=True),
        #: One-off fee as a percentage of the amount advanced.
        sa.Column("arrangement_fee_pct", sa.Numeric(6, 3), nullable=True),
        #: Criteria the bank states publicly. Checked where the platform has the data and
        #: reported as unverifiable where it does not.
        sa.Column("min_age", sa.Integer(), nullable=True),
        sa.Column("min_months_as_customer", sa.Integer(), nullable=True),
        sa.Column("requirements", postgresql.JSONB(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_loan_products_tenant_key", "loan_products",
                    ["tenant_id", "product_key"], unique=True)

    op.create_table(
        "loan_applications",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True,
                  server_default=sa.text("gen_random_uuid()")),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("tenant_banks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("reference_code", sa.String(24), nullable=False),
        #: SET NULL, not CASCADE: retiring a product must not erase the applications made for it.
        sa.Column("product_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("loan_products.id", ondelete="SET NULL"), nullable=True),
        sa.Column("product_key", sa.String(64), nullable=True),
        sa.Column("product_name", sa.String(160), nullable=True),
        sa.Column("customer_external_id", sa.String(128), nullable=False),
        sa.Column("customer_name", sa.String(160), nullable=True),
        sa.Column("amount", sa.Numeric(18, 2), nullable=False),
        sa.Column("currency", sa.String(3), nullable=True),
        sa.Column("term_months", sa.Integer(), nullable=True),
        #: Copied from the product at the moment of asking, so the record says what the customer
        #: was told rather than what the product costs today.
        sa.Column("quoted_rate_pct", sa.Numeric(6, 3), nullable=True),
        sa.Column("estimated_monthly", sa.Numeric(18, 2), nullable=True),
        #: submitted → under_review → approved | declined | withdrawn. Only a person moves it
        #: past `submitted`; nothing in this codebase writes an approval.
        sa.Column("status", sa.String(24), nullable=False, server_default="submitted"),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("session_id", sa.String(128), nullable=True),
        sa.Column("context", postgresql.JSONB(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    )
    op.create_index("ix_loan_applications_reference", "loan_applications",
                    ["tenant_id", "reference_code"], unique=True)
    op.create_index("ix_loan_applications_customer", "loan_applications",
                    ["tenant_id", "customer_external_id", "created_at"])

    for table in ("loan_products", "loan_applications"):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        # FORCE so the table owner is constrained too — without it a superuser-owned connection
        # silently sees every tenant, which never shows up in testing and always in production.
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
    for table in ("loan_applications", "loan_products"):
        op.execute(f"DROP POLICY IF EXISTS {table}_tenant_isolation ON {table}")
    op.drop_index("ix_loan_applications_customer", table_name="loan_applications")
    op.drop_index("ix_loan_applications_reference", table_name="loan_applications")
    op.drop_table("loan_applications")
    op.drop_index("ix_loan_products_tenant_key", table_name="loan_products")
    op.drop_table("loan_products")
