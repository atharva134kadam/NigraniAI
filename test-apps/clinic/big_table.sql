-- One table of 1 million rows, for checking that scans and pages stay fast and gentle on big tables
-- (no query over 20 seconds, never more than 4 connections). PostgreSQL only. Load it after seed_data.sql:
--   docker exec -i clinic-postgres-1 psql -q -U nigrani_admin -d clinic < big_table.sql
-- Each row is one visit of a patient (made-up kinds and times; patient_id points at the seeded patients).
DROP TABLE IF EXISTS visit_events;
CREATE TABLE visit_events (
    id BIGSERIAL PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    event_at TIMESTAMPTZ NOT NULL,
    kind VARCHAR(20) NOT NULL,
    note TEXT
);
INSERT INTO visit_events (patient_id, event_at, kind, note)
SELECT p.ids[1 + (g % array_length(p.ids, 1))],
       TIMESTAMPTZ '2025-01-01 00:00:00+00' + (g * INTERVAL '31 seconds'),
       (ARRAY['check_in', 'consult', 'lab', 'pharmacy', 'billing'])[1 + g % 5],
       CASE WHEN g % 7 = 0 THEN 'follow-up' END
FROM generate_series(1, 1000000) AS g,
     (SELECT array_agg(id ORDER BY id) AS ids FROM patients) AS p;
CREATE INDEX visit_events_patient ON visit_events (patient_id);
ANALYZE visit_events;
GRANT SELECT ON visit_events TO nigrani_reader;
