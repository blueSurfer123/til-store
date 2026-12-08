-- Run as the postgres superuser:  sudo -u postgres psql -f db_user.sql
-- Replace the two <...> passwords BEFORE running. Do not commit real passwords.
--
-- Two roles (the names the server already uses):
--   til_owner  owns the database and schema; used ONLY for `migrate` / `createcachetable`
--   til_app    what Django runs as (DB_USER in .env); DML only, no CREATE/ALTER/DROP

CREATE DATABASE til_db;
CREATE ROLE til_owner LOGIN PASSWORD '<OWNER_PASSWORD>';
CREATE ROLE til_app   LOGIN PASSWORD '<APP_PASSWORD>'
    NOSUPERUSER NOCREATEDB NOCREATEROLE;
ALTER DATABASE til_db OWNER TO til_owner;
REVOKE ALL ON DATABASE til_db FROM PUBLIC;
GRANT CONNECT ON DATABASE til_db TO til_app;

\c til_db
REVOKE ALL ON SCHEMA public FROM PUBLIC;
ALTER SCHEMA public OWNER TO til_owner;
GRANT USAGE ON SCHEMA public TO til_app;

-- After `migrate` has run as til_owner, run the block below as til_owner
-- (re-run it after any later migration that adds tables).

GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA public TO til_app;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO til_app;

-- DELETE on the app's own data. Deleting a game (GameViewSet) or a user (Django
-- admin) cascades through orders, transactions, refunds, library, cart and
-- notifications, so all backend_* tables need it, plus sessions, the DB cache,
-- group membership and the admin log.
-- Left out on purpose: django_migrations, django_content_type, auth_permission
-- (only migrate changes those, and it runs as til_owner).
DO $$
DECLARE t text;
BEGIN
    FOR t IN
        SELECT tablename FROM pg_tables
        WHERE schemaname = 'public'
          AND (tablename LIKE 'backend\_%'
               OR tablename IN ('django_session', 'til_cache', 'django_admin_log',
                                'auth_group', 'auth_group_permissions'))
    LOOP
        EXECUTE format('GRANT DELETE ON %I TO til_app', t);
    END LOOP;
END $$;

-- So future tables created by til_owner get the same SELECT/INSERT/UPDATE grants
-- (DELETE on a new backend_* table still needs the block above re-run).
ALTER DEFAULT PRIVILEGES FOR ROLE til_owner IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE ON TABLES TO til_app;
ALTER DEFAULT PRIVILEGES FOR ROLE til_owner IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO til_app;
