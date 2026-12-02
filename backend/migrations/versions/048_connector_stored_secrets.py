"""Credentials stored on the connector row, encrypted, so the console can finish the job.

Revision ID: 048_connector_stored_secrets
Revises: 047_bank_areas
Create Date: 2026-09-14

A connector could only name an environment variable. That kept secrets out of the database,
which is the right instinct — but it meant the console could configure a bank's integration
right up to the credential and then stop, and the person doing the configuring was never the
person who could restart the host. Every "onboarding is configuration, not code" claim died on
that one field.

``secret_ciphertext`` closes it. The plaintext never touches this table and the key is not in
the database, so a dump is useless on its own; ``secret_box`` holds the reasoning.

The environment variable still wins where it is set, so this is additive in the strictest
sense: existing deployments behave exactly as before until somebody enters a credential in the
console, and an operator who prefers a secrets manager never has to.

``secret_updated_at`` exists so the console can say *when* a credential was set. "A credential
is present" is not enough to act on when an integration starts failing — the question is always
whether it predates the change somebody made last week.
"""
from alembic import op
import sqlalchemy as sa

revision = "048_connector_stored_secrets"
down_revision = "047_bank_areas"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "tenant_action_connectors",
        sa.Column("secret_ciphertext", sa.LargeBinary(), nullable=True),
    )
    op.add_column(
        "tenant_action_connectors",
        sa.Column("secret_updated_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("tenant_action_connectors", "secret_updated_at")
    op.drop_column("tenant_action_connectors", "secret_ciphertext")
