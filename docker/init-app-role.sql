-- Creates the local login role that the row-level security policies apply to.
-- PostgreSQL runs this file when it first creates the data volume. Migration 063
-- gives the group its table privileges.
SELECT 'CREATE ROLE mixd_readwrite NOLOGIN'
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'mixd_readwrite') \gexec

CREATE ROLE mixd_app LOGIN PASSWORD 'mixd_app' IN ROLE mixd_readwrite;
