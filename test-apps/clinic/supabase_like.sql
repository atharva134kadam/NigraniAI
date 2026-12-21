-- A PostgreSQL that behaves like a Supabase project for the row-level security (RLS) checks of the Supabase
-- database login (dashboard/connectors/supabase_db.py). Load as the admin into an empty database:
--   docker exec -i <container> psql -q -U postgres -d postgres < supabase_like.sql
-- Five tables, one for each case the wizard's Test must tell apart. All data is made up.
CREATE SCHEMA IF NOT EXISTS auth;
CREATE OR REPLACE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS
  $$ SELECT nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'authenticated') THEN CREATE ROLE authenticated NOLOGIN; END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'nigrani_reader') THEN
    CREATE ROLE nigrani_reader LOGIN PASSWORD 'reader_secret';
  END IF;
END $$;
GRANT USAGE ON SCHEMA public, auth TO nigrani_reader;

CREATE TABLE rooms (id serial PRIMARY KEY, name text, floor int);                   -- no RLS: visible
CREATE TABLE guests (id uuid PRIMARY KEY, full_name text, email text, phone text);  -- RLS, policy for the signed-in owner only: filtered
CREATE TABLE bookings (id serial PRIMARY KEY, guest_id uuid REFERENCES guests(id), room_id int REFERENCES rooms(id));  -- RLS, no policy: hidden
CREATE TABLE notices (id serial PRIMARY KEY, body text);                            -- RLS, a policy for everyone: visible
INSERT INTO rooms (name, floor) SELECT 'Room ' || g, 1 + g / 10 FROM generate_series(1, 30) g;
INSERT INTO guests SELECT gen_random_uuid(), 'Guest ' || g, 'guest' || g || '@example.test', '98765' || lpad(g::text, 5, '0') FROM generate_series(1, 40) g;
INSERT INTO bookings (guest_id, room_id) SELECT id, 1 + (row_number() OVER ()) % 30 FROM guests;
INSERT INTO notices (body) VALUES ('Check-out is at 11:00'), ('Breakfast 7:00-10:30');
GRANT SELECT ON ALL TABLES IN SCHEMA public TO nigrani_reader, authenticated;
CREATE TABLE payments (id serial PRIMARY KEY, booking_id int REFERENCES bookings(id), amount numeric);  -- made after the GRANT: no_select
INSERT INTO payments (booking_id, amount) SELECT id, 1000 + id FROM bookings;

ALTER TABLE guests ENABLE ROW LEVEL SECURITY;
CREATE POLICY own_row ON guests FOR SELECT TO authenticated, nigrani_reader USING (auth.uid() = id);
ALTER TABLE bookings ENABLE ROW LEVEL SECURITY;
ALTER TABLE notices ENABLE ROW LEVEL SECURITY;
CREATE POLICY everyone ON notices FOR SELECT USING (true);
ANALYZE;
