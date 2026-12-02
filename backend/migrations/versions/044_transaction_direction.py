"""Which way the money went.

Revision ID: 044_transaction_direction
Revises: 043_platform_user_display_name
Create Date: 2026-08-25

``transactions`` recorded amount, merchant, channel and time, and nowhere whether the money came
in or went out. Every row was implicitly an outflow: 461,268 rows for the live tenant, zero
negative amounts, zero counterparties, and merchant categories that are all spending.

That single missing column is what made a whole class of ordinary question unanswerable — "how
much came in this month", "when was my last salary paid", "did that refund arrive", "show me
credits only". Worse than unanswerable: the transaction handlers claimed those questions anyway
and answered them from outflow data, so a customer asking when their salary landed was shown a
list of their own card spending. A missing column produced a confidently wrong answer.

Nullable with a backfill rather than NOT NULL with a default. Every existing row genuinely is a
debit and is marked so, but a row arriving from a bank that does not send direction must be
distinguishable from one that does — NULL means "this feed does not tell us", which the
assistant can say honestly, and a DEFAULT would quietly relabel unknown money as spending.
"""
from alembic import op
import sqlalchemy as sa

revision = "044_transaction_direction"
down_revision = "043_platform_user_display_name"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transactions", sa.Column("direction", sa.String(6), nullable=True))
    # Everything already here is an outflow — verified before writing this, not assumed.
    op.execute("UPDATE transactions SET direction = 'debit' WHERE direction IS NULL")
    # Answering "money in this month" means filtering by direction inside a date range for one
    # customer, which is exactly this index.
    op.create_index(
        "ix_transactions_customer_direction_ts",
        "transactions",
        ["customer_id", "direction", "tx_timestamp"],
    )


def downgrade() -> None:
    op.drop_index("ix_transactions_customer_direction_ts", table_name="transactions")
    op.drop_column("transactions", "direction")
