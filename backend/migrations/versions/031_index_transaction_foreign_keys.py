"""Index the foreign keys that point at transactions.

Revision ID: 031_index_transaction_fks
Revises: 030_widen_model_version
Create Date: 2026-07-28

Postgres indexes the *referenced* side of a foreign key automatically and the referencing
side not at all. Every delete from `transactions` therefore has to prove no child row still
points at each removed row, and without an index that proof is a sequential scan of the whole
child table, once per deleted row.

`transaction_fingerprints.transaction_id` had no index and 136,963 rows, so clearing a
tenant's 89,924 transactions meant on the order of ten billion row comparisons. The delete
did not fail; it simply did not finish. `fraud_alerts.transaction_id` has the same gap and
grows with alert volume.

This is not only a housekeeping problem. The retention purge deletes aged transactions on a
schedule, and tenant offboarding removes them wholesale — both run the same query shape, and
both would stall as the book grows. The two indexes below cost a little write throughput and
turn each check into a lookup.

`fraud_outcomes` and `fraud_scores` already carry theirs.
"""
from alembic import op

revision = "031_index_transaction_fks"
down_revision = "030_widen_model_version"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_index(
        "idx_transaction_fingerprints_transaction_id",
        "transaction_fingerprints",
        ["transaction_id"],
    )
    op.create_index(
        "idx_fraud_alerts_transaction_id",
        "fraud_alerts",
        ["transaction_id"],
    )


def downgrade() -> None:
    op.drop_index("idx_fraud_alerts_transaction_id", table_name="fraud_alerts")
    op.drop_index("idx_transaction_fingerprints_transaction_id", table_name="transaction_fingerprints")
