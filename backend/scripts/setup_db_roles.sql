-- Least-privilege application role for BankAI.
--
-- Run once per environment as a superuser:
--     psql -U postgres -d ai_platform -v app_password="'<secret>'" \
--          -f backend/scripts/setup_db_roles.sql
--
-- Why: the API previously connected as the superuser that owns the schema. Superusers
-- bypass row-level security unconditionally, so the tenant isolation policies never
-- filtered anything. Enforcement requires a role that is neither superuser, nor the
-- table owner, nor BYPASSRLS. This role is exactly that: it can read and write rows,
-- and nothing else -- no DDL, no role management, no bypass.
--
-- Schema migrations continue to run as the owner (see ADMIN_DATABASE_URL).

\set ON_ERROR_STOP on

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'bankai_app') THEN
        CREATE ROLE bankai_app LOGIN;
    END IF;
END
$$;

-- Explicitly strip anything that would defeat RLS, in case the role pre-existed.
ALTER ROLE bankai_app NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE INHERIT;
ALTER ROLE bankai_app PASSWORD :app_password;

GRANT CONNECT ON DATABASE ai_platform TO bankai_app;
GRANT USAGE ON SCHEMA public TO bankai_app;

-- DML only. No TRUNCATE (it is not filtered by RLS predicates), no ownership.
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO bankai_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO bankai_app;

-- Tables created by future migrations must be reachable too. These defaults apply to
-- objects created by the role running this script, which is the same role that runs
-- migrations.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO bankai_app;
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO bankai_app;
