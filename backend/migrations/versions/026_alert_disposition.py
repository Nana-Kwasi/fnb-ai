"""Let an analyst's verdict become a training label.

Revision ID: 026_alert_disposition
Revises: 025_transaction_counterparty
Create Date: 2026-07-28

Background
----------
Alerts could be moved OPEN → CLOSED, but "closed" says nothing about what the reviewer
concluded, and closing one wrote no FraudOutcome. The consequence was that the model learned
nothing from human review: every label in the system came from a seed script, and a fraud
analyst could work a queue all week without a single one of those judgements reaching the
model.

These columns record the verdict, who reached it and when. The "when" matters as much as the
verdict: point-in-time features gate on FraudOutcome.created_at, so a label must carry the
moment it became known or it will leak backwards into transactions that predate it.
"""
from alembic import op
import sqlalchemy as sa

revision = "026_alert_disposition"
down_revision = "025_transaction_counterparty"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("fraud_alerts", sa.Column("disposition", sa.String(32), nullable=True))
    op.add_column("fraud_alerts", sa.Column("disposed_by", sa.String(128), nullable=True))
    op.add_column("fraud_alerts", sa.Column("disposed_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("fraud_alerts", sa.Column("disposition_notes", sa.Text(), nullable=True))
    op.create_index("ix_fraud_alerts_disposition", "fraud_alerts", ["tenant_id", "disposition"])


def downgrade() -> None:
    op.drop_index("ix_fraud_alerts_disposition", table_name="fraud_alerts")
    op.drop_column("fraud_alerts", "disposition_notes")
    op.drop_column("fraud_alerts", "disposed_at")
    op.drop_column("fraud_alerts", "disposed_by")
    op.drop_column("fraud_alerts", "disposition")
