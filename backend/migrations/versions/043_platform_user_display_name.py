"""The name a customer sees when a person joins their conversation.

Revision ID: 043_platform_user_display_name
Revises: 042_product_specialists
Create Date: 2026-08-25

``platform_users`` had no name on it at all — only an email — so the customer-facing name for an
agent was guessed from the local part of their address. That works for ``ama.mensah@bank.com``
and fails for everyone else: ``franciskontoh4@gmail.com`` has no separator to split on, and the
guess "Franciskontoh" is a run-together login rather than a name, so agent_identity correctly
refused it and fell back to the generic label. The customer then read "Customer care · human
agent" above every message, and the handoff banner said "Customer care from customer care is on
this" — which reads as a placeholder nobody finished, at the exact moment the bank most needs to
look like it has people.

Guessing harder is the wrong fix. An address is a login, not an identity, and there is no rule
that turns one into the other safely for every bank's convention. So the name becomes a field:
set once per agent, shown to customers, and empty until somebody fills it in — at which point
the fallback still applies, which is the honest behaviour rather than a bad guess.

Nullable on purpose. Every existing row keeps working and keeps the fallback until a bank fills
the names in; a NOT NULL column would have meant inventing a value for each of them here.
"""
from alembic import op
import sqlalchemy as sa

revision = "043_platform_user_display_name"
down_revision = "042_product_specialists"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "platform_users",
        sa.Column("display_name", sa.String(120), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("platform_users", "display_name")
