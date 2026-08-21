"""Add the behaviour-profile columns the model already declares.

Revision ID: 037_behaviour_profile_columns
Revises: 036_care_uploads
Create Date: 2026-08-17

``CustomerBehaviourProfile`` declares six columns the table never had: the four JSON
distributions (hour, country, channel, per-channel velocity) and the median/IQR pair. The model
and the schema had simply drifted.

The consequence was not a missing feature but a broken one. Any ORM *entity* load of this table
selects every mapped column, so `select(CustomerBehaviourProfile)` raised
``UndefinedColumnError: column customer_behaviour_profile.hour_histogram does not exist`` —
which is what `GET` customer-risk in routers/fraud.py does. Code that hand-picked columns
(care_profile) kept working, so the failure looked like an endpoint bug rather than a schema one.

Adding the columns rather than trimming the model: the median and IQR are the robust spread
measures a per-customer amount baseline actually wants — an average and a max are both dragged
around by one outlier, which for fraud is precisely the row you care about — and the histograms
are what a velocity or unusual-hour check compares against. The model was written for where this
is going; the table was left behind.

All nullable with no backfill here: computing them is the job of
``scripts/backfill_behaviour_profiles.py``, and a wrong default would be a baseline the fraud
side would compare real transactions against.
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "037_behaviour_profile_columns"
down_revision = "036_care_uploads"
branch_labels = None
depends_on = None

_JSON_COLUMNS = (
    # Transactions by hour of day, for "this happened at 3am and that is unlike them".
    "hour_histogram",
    # Transactions by country, so a first-time country is distinguishable from a usual one.
    "country_histogram",
    # Share of activity per channel (card, transfer, ATM, mobile).
    "channel_profile",
    # Normal transactions-per-window per channel; velocity means nothing without a baseline.
    "velocity_baseline_by_channel",
)


def upgrade() -> None:
    for name in _JSON_COLUMNS:
        op.add_column(
            "customer_behaviour_profile",
            sa.Column(name, postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )
    # Numeric(18, 4) to match amount and the existing avg/max columns on this table: a median
    # stored at lower precision than the amounts it summarises would disagree with them.
    op.add_column(
        "customer_behaviour_profile",
        sa.Column("median_transaction", sa.Numeric(18, 4), nullable=True),
    )
    op.add_column(
        "customer_behaviour_profile",
        sa.Column("iqr_transaction", sa.Numeric(18, 4), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("customer_behaviour_profile", "iqr_transaction")
    op.drop_column("customer_behaviour_profile", "median_transaction")
    for name in reversed(_JSON_COLUMNS):
        op.drop_column("customer_behaviour_profile", name)
