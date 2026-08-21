"""Widen fraud_scores.model_version to hold a real model identifier.

Revision ID: 030_widen_model_version
Revises: 029_fraud_score_decision_audit
Create Date: 2026-07-28

The column was varchar(20), sized for the build constant "1.0.0". Per-tenant training
produces versions of the form ``tenant-20260727181803`` — 21 characters — so the first
score written against a per-tenant model would have failed with a truncation error at
insert time, after the decision had been computed. It went unnoticed because the tenants
carrying per-tenant models had not been scored through this endpoint since they were
registered.

model_registry.version is varchar(64); the audit column should match the thing it records.
"""
from alembic import op
import sqlalchemy as sa

revision = "030_widen_model_version"
down_revision = "029_fraud_score_decision_audit"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column("fraud_scores", "model_version",
                    existing_type=sa.String(20), type_=sa.String(64), existing_nullable=False)


def downgrade() -> None:
    op.alter_column("fraud_scores", "model_version",
                    existing_type=sa.String(64), type_=sa.String(20), existing_nullable=False)
