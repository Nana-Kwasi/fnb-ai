"""Generic response field mapping for action connectors.

Revision ID: 035_connector_response_map
Revises: 034_tenant_action_connectors
Create Date: 2026-07-30

Card actions needed one value out of the bank's response (the card status), so
``response_status_path`` was enough. Balance needs two — the amount and the currency — and
the next capability will need others. Rather than adding a column per field per capability,
connectors now carry ``response_map``: {our_field: "dotted.path.in.their.response"}.
"""

import sqlalchemy as sa
from alembic import op

revision = "035_connector_response_map"
down_revision = "034_tenant_action_connectors"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("tenant_action_connectors", sa.Column("response_map", sa.JSON(), nullable=True))


def downgrade() -> None:
    op.drop_column("tenant_action_connectors", "response_map")
