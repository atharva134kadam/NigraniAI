package ai.nigrani.logs;

import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.time.Instant;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PgAuditTest {

    private static final Instant NOW = Instant.parse("2027-01-19T10:00:00Z");

    private static ObjectNode stored(ObjectNode mapped) throws Exception {
        mapped.put("logged_at", "2027-01-19T09:16:40.511Z");
        return DbValidator.finish(mapped, NOW, "pgaudit");
    }

    @Test
    void readsAReadRecordLikeTheContractExample() throws Exception {
        ObjectNode m = PgAudit.read("2027-01-19 09:16:40.511 UTC [48211] reports_user@hotel_db LOG:  AUDIT: SESSION,41,1,READ,SELECT,TABLE,public.guests,"
                + "\"SELECT * FROM public.guests WHERE id = 812\",<not logged>", "reports_user", "hotel_db");
        ObjectNode out = stored(m);
        assertEquals("SELECT", out.get("operation").asText());
        assertEquals("db_query", out.get("event").asText());
        assertEquals("public.guests", out.get("db_table").asText());
        assertEquals("hotel_db", out.get("service").asText());
        assertEquals("reports_user", out.get("db_user").asText());
        assertEquals("SELECT * FROM public.guests WHERE id = ?", out.get("sql_template").asText());
        assertEquals("fc091ac42582cbe5", out.get("query_fingerprint").asText());
        assertEquals("SELECT on public.guests by reports_user", out.get("message").asText());
        assertEquals("READ", out.at("/details/pgaudit_class").asText());
        assertEquals(41, out.at("/details/statement_id").asInt());
    }

    @Test
    void writesAndQuotedStatements() throws Exception {
        ObjectNode out = stored(PgAudit.read("AUDIT: SESSION,3,1,WRITE,INSERT,TABLE,public.guests,"
                + "\"INSERT INTO public.guests (name, note) VALUES ('Asha, \"\"VIP\"\"', 'x')\",<not logged>", "app", null));
        assertEquals("INSERT", out.get("operation").asText());
        assertEquals("INSERT INTO public.guests (name, note) VALUES (?)", out.get("sql_template").asText());
        assertEquals("postgres", out.get("service").asText(), "no database name: postgres");
        assertFalse(out.toString().contains("Asha"));

        ObjectNode notLogged = stored(PgAudit.read("AUDIT: OBJECT,9,1,WRITE,TRUNCATE TABLE,TABLE,public.logs,<not logged>,<not logged>", null, "db"));
        assertEquals("TRUNCATE", notLogged.get("operation").asText());
        assertNull(notLogged.get("sql_template").textValue());
        assertEquals("OBJECT", notLogged.at("/details/pgaudit_type").asText());
    }

    @Test
    void schemaChanges() throws Exception {
        ObjectNode add = stored(PgAudit.read("AUDIT: SESSION,7,1,DDL,ALTER TABLE,TABLE,public.guests,\"ALTER TABLE public.guests ADD COLUMN passport_no text\",<not logged>", "postgres", "postgres"));
        assertEquals("db_schema_change", add.get("event").asText());
        assertEquals("DDL", add.get("operation").asText());
        assertEquals("add_column", add.get("schema_change").asText());
        assertEquals("passport_no", add.get("schema_column").asText());
        assertEquals("text", add.get("column_type").asText());
        assertEquals("ALTER TABLE on public.guests by postgres: add column passport_no", add.get("message").asText());

        record Case(String sql, String change, String column, String type) {}
        for (Case c : List.of(
                new Case("ALTER TABLE ONLY public.guests ADD IF NOT EXISTS \"Phone No\" varchar(20) NOT NULL", "add_column", "Phone No", "varchar(20)"),
                new Case("alter table guests drop column if exists aadhaar", "drop_column", "aadhaar", null),
                new Case("ALTER TABLE guests ALTER COLUMN dob SET DATA TYPE date USING dob::date", "alter_column", "dob", "date"),
                new Case("CREATE TABLE IF NOT EXISTS public.visits (id bigint)", "create_table", null, null),
                new Case("DROP TABLE IF EXISTS public.visits", "drop_table", null, null))) {
            ObjectNode out = stored(PgAudit.read("AUDIT: SESSION,1,1,DDL,X,TABLE,,\"" + c.sql().replace("\"", "\"\"") + "\",<not logged>", "postgres", null));
            assertEquals(c.change(), out.get("schema_change").asText(), c.sql());
            assertEquals(c.column(), out.get("schema_column").textValue(), c.sql());
            if (c.type() != null) assertEquals(c.type(), out.get("column_type").asText(), c.sql());
            assertTrue(out.hasNonNull("db_table"), "table taken from the statement: " + c.sql());
        }
        ObjectNode other = stored(PgAudit.read("AUDIT: SESSION,2,1,DDL,CREATE INDEX,INDEX,public.i,\"CREATE INDEX i ON t (a)\",<not logged>", null, null));
        assertEquals("db_schema", other.get("event").asText());
        assertNull(other.get("schema_change").textValue());
    }

    @Test
    void otherClassesAndBadLines() throws Exception {
        assertEquals("ROLE", stored(PgAudit.read("AUDIT: SESSION,1,1,ROLE,GRANT,,,\"GRANT SELECT ON t TO x\",<not logged>", null, null)).get("operation").asText());
        assertEquals("OTHER", stored(PgAudit.read("AUDIT: SESSION,1,1,MISC,SET,,,\"SET search_path = public\",<not logged>", null, null)).get("operation").asText());
        assertThrows(PgAudit.NotAudit.class, () -> PgAudit.read("LOG: checkpoint starting", null, null));
        assertThrows(PgAudit.NotAudit.class, () -> PgAudit.read("AUDIT: SESSION,1,1", null, null));
    }
}
