"""Stop entity_profiles carrying 2.2 GB of empty pages.

The table holds 26,270 rows whose JSON content totals about 8 MB. Its heap was 2,250 MB.

Nothing is wrong with the data — the table is one of the busiest in the schema. It had taken
**217.7 million updates**, roughly 8,300 per row, because a behaviour profile is rewritten
every time the customer transacts. Under MVCC each update writes a new row version and leaves
the old one dead, and while autovacuum was keeping up (0 dead tuples, 8,842 runs), VACUUM only
frees space *inside* pages for reuse. It never hands it back to the filesystem, so the heap
ratchets upward and never comes down.

Two changes here, both aimed at the update path rather than the symptom:

1. **Drop ix_entity_profiles_lookup.** It indexes (tenant_id, entity_type, entity_key) — exactly
   the primary key's columns, in the same order. It was pure duplication: 74 MB of index taking
   31,296 scans against the primary key's 217,735,128, and, far more expensive, a second index
   that every non-HOT update had to maintain.

2. **Leave room in each page (fillfactor 70) and vacuum this table harder.** Only 45% of those
   updates were HOT. A HOT update rewrites the row in place and touches no index at all; it is
   possible only when the page has free space and no indexed column changed. With the duplicate
   index gone and a page left 30% empty on purpose, far more updates qualify — which is what
   stops the bloat forming rather than cleaning it up afterwards.

Reclaiming the 2.2 GB already on disk needs a table rewrite, which takes an ACCESS EXCLUSIVE
lock and cannot run inside a transaction, so it is not done here. Run it in a maintenance window:

    VACUUM (FULL, ANALYZE) entity_profiles;

or, on a live database where the lock is unacceptable, pg_repack, which does the same rewrite
without blocking reads and writes.
"""
from alembic import op

revision = "049_entity_profiles_churn"
down_revision = "048_connector_stored_secrets"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Redundant with entity_profiles_pkey. IF EXISTS because a database provisioned after this
    # point may never have had it.
    op.execute("DROP INDEX IF EXISTS ix_entity_profiles_lookup")

    # 70 leaves each page 30% free so an updated row can stay on its own page — the condition
    # for a HOT update. Applies to pages written from here on; the rewrite above applies it to
    # what already exists.
    op.execute("ALTER TABLE entity_profiles SET (fillfactor = 70)")

    # The defaults assume a table that is read more than written. This one is written constantly,
    # and the default 20% scale factor means autovacuum waits for ~5,000 dead rows on 26,000
    # live ones before it runs. A flat threshold with a small scale factor keeps it close behind.
    op.execute(
        "ALTER TABLE entity_profiles SET ("
        " autovacuum_vacuum_scale_factor = 0.02,"
        " autovacuum_vacuum_threshold = 1000,"
        " autovacuum_analyze_scale_factor = 0.05"
        ")"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE entity_profiles RESET ("
        " autovacuum_vacuum_scale_factor,"
        " autovacuum_vacuum_threshold,"
        " autovacuum_analyze_scale_factor"
        ")"
    )
    op.execute("ALTER TABLE entity_profiles SET (fillfactor = 100)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_entity_profiles_lookup "
        "ON entity_profiles (tenant_id, entity_type, entity_key)"
    )
