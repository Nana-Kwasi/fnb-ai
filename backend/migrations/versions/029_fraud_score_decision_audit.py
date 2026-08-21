"""Record the threshold a decision was made against, not just the score.

Revision ID: 029_fraud_score_decision_audit
Revises: 028_feature_shadow_runs
Create Date: 2026-07-28

Thresholds are not constant: they move with the rolling percentile of recent scores in the
same segment/corridor/channel bucket, with the adaptive risk modifier, and — once cost-based
thresholds are enabled — with the amount at stake. Two identical scores minutes apart can
therefore get different decisions, correctly.

Storing only the score made a decision unreproducible: you could see that a transaction
scored 0.62 and was blocked, but not what 0.62 was compared against, so neither an
investigator answering a customer nor a regulator auditing an outcome could reconstruct it.
These columns close that: score, threshold and the policy in force at the moment of the call.
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "029_fraud_score_decision_audit"
down_revision = "028_feature_shadow_runs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    is_pg = op.get_bind().dialect.name == "postgresql"
    op.add_column("fraud_scores", sa.Column("block_threshold", sa.Numeric(8, 5), nullable=True))
    op.add_column("fraud_scores", sa.Column("otp_threshold", sa.Numeric(8, 5), nullable=True))
    op.add_column("fraud_scores", sa.Column(
        "policy_snapshot", postgresql.JSONB if is_pg else sa.JSON, nullable=True))


def downgrade() -> None:
    op.drop_column("fraud_scores", "policy_snapshot")
    op.drop_column("fraud_scores", "otp_threshold")
    op.drop_column("fraud_scores", "block_threshold")
