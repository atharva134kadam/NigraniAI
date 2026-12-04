
-- PostgreSQL read-only user

CREATE ROLE nigrani_reader LOGIN PASSWORD 'reader_secret';

GRANT USAGE ON SCHEMA public TO nigrani_reader;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO nigrani_reader;

ALTER DEFAULT PRIVILEGES IN SCHEMA public
GRANT SELECT ON TABLES TO nigrani_reader;
