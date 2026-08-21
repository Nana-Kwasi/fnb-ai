"""Record who the money went to, so the graph can see account-to-account flow.

Revision ID: 025_transaction_counterparty
Revises: 024_graph_snapshots
Create Date: 2026-07-27

Background
----------
``build_transaction_graph`` has always documented three edge types — shared device, shared
IP and P2P transfer — but only ever built the first two, because ``transactions`` had no
counterparty column to build the third from. The consequence is that the graph could only
connect accounts through shared infrastructure. That catches a ring careless enough to
reuse a handset and misses one that is not, which is the wrong way round: mule networks are
defined by money movement between accounts, not by device hygiene.

Two nullable columns, because a counterparty either sits on this bank's book or it does not:

  counterparty_customer_id  internal — joins the account graph directly
  counterparty_ref          external account/bank reference (hashed upstream). Several
                            accounts paying one external reference is itself a funnel.

Both are nullable and unset on historical rows, so nothing that does not supply them is
affected. Indexed because the graph builder and ring detector both group by them.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "025_transaction_counterparty"
down_revision = "024_graph_snapshots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"
    uuid_type = postgresql.UUID(as_uuid=True) if is_pg else sa.String(36)

    op.add_column("transactions", sa.Column("counterparty_customer_id", uuid_type, nullable=True))
    op.add_column("transactions", sa.Column("counterparty_ref", sa.String(255), nullable=True))
    op.create_foreign_key(
        "fk_transactions_counterparty_customer",
        "transactions", "customers",
        ["counterparty_customer_id"], ["id"],
    )
    op.create_index(
        "ix_transactions_counterparty",
        "transactions",
        ["tenant_id", "counterparty_customer_id"],
    )
    op.create_index(
        "ix_transactions_counterparty_ref",
        "transactions",
        ["tenant_id", "counterparty_ref"],
    )


def downgrade() -> None:
    op.drop_index("ix_transactions_counterparty_ref", table_name="transactions")
    op.drop_index("ix_transactions_counterparty", table_name="transactions")
    op.drop_constraint("fk_transactions_counterparty_customer", "transactions", type_="foreignkey")
    op.drop_column("transactions", "counterparty_ref")
    op.drop_column("transactions", "counterparty_customer_id")
