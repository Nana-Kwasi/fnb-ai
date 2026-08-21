"""Functional index for the merchant-entity feature lookups.

Revision ID: 032_index_merchant_entity
Revises: 031_index_transaction_fks
Create Date: 2026-07-28

The merchant fraud-ratio and volume features identify a merchant as
``coalesce(merchant_id, merchant_category)`` — merchant_id when the caller sends one, the
category as a fallback when they do not. Wrapping the columns in a function means no index on
either column can serve the predicate, so every one of these lookups scanned the tenant's
transactions.

That stayed tolerable while the book was small and became the binding constraint the moment
it was not. On a 652k-row table a single one of these counts took 49 seconds, and feature
generation runs several per scored transaction: a training run that had taken minutes was
projected at over two hours and getting slower as it went, because the scan grows with the
book while the work per row does not.

Indexing the expression itself takes the same query to 42ms — about a thousandfold. The
column order matches the predicate: tenant first to isolate the book, then the merchant
entity, then the timestamp so the point-in-time bound is a range scan rather than a filter.

Worth remembering as a general point about this codebase: the feature layer is full of
point-in-time predicates like this one, and each is a sequential scan unless an index matches
the *expression* the query actually uses.
"""
from alembic import op

revision = "032_index_merchant_entity"
down_revision = "031_index_transaction_fks"
branch_labels = None
depends_on = None

_INDEX = "idx_txn_tenant_merchant_entity_time"


def upgrade() -> None:
    # IF NOT EXISTS because this index was created by hand to unblock a training run before
    # being written up as a migration; the environment it was created in must still be able
    # to stamp this revision.
    op.execute(
        f"CREATE INDEX IF NOT EXISTS {_INDEX} ON transactions "
        "(tenant_id, (coalesce(merchant_id, merchant_category)), tx_timestamp)"
    )


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {_INDEX}")
