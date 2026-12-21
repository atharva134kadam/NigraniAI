package ai.nigrani.logs;

import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.time.Instant;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PostgresLogTest {

    static final Instant NOW = Instant.parse("2026-12-21T12:00:00Z");

    /** A PostgreSQL log with log_line_prefix = '%m [%p] %q%u@%d ' and pgAudit, log_statement=mod, log_connections. */
    static final String LOG = """
            2026-12-21 10:15:02.123 UTC [4242] app_backend@hotel_db LOG:  AUDIT: SESSION,41,1,READ,SELECT,TABLE,public.guests,"SELECT * FROM public.guests WHERE email = 'priya@gmail.com'",<not logged>
            2026-12-21 10:15:03.000 UTC [4242] app_backend@hotel_db ERROR:  duplicate key value violates unique constraint "guests_email_key"
            2026-12-21 10:15:03.000 UTC [4242] app_backend@hotel_db DETAIL:  Key (email)=(priya@gmail.com) already exists.
            2026-12-21 10:15:03.000 UTC [4242] app_backend@hotel_db STATEMENT:  INSERT INTO public.guests (email, phone) VALUES ('priya@gmail.com', '9876543210');
            2026-12-21 10:15:04.000 UTC [4243] app_backend@hotel_db LOG:  duration: 1532.410 ms  statement: SELECT * FROM public.bookings b
            \tJOIN public.guests g ON g.id = b.guest_id WHERE g.phone = '9876543210'
            2026-12-21 10:15:05.000 UTC [4244] [unknown]@[unknown] LOG:  connection received: host=10.0.0.5 port=5555
            2026-12-21 10:15:05.010 UTC [4244] app_backend@hotel_db LOG:  connection authorized: user=app_backend database=hotel_db application_name=psql
            2026-12-21 10:15:06.000 UTC [61] LOG:  checkpoint starting: time
            2026-12-21 10:15:07.000 UTC [4245] app_backend@hotel_db LOG:  statement: UPDATE public.guests SET phone = '9123456789' WHERE id = 7
            2026-12-21 10:15:07.100 UTC [4245] app_backend@hotel_db LOG:  statement: BEGIN
            2026-12-21 15:45:08.000 IST [4246] intruder@hotel_db FATAL:  password authentication failed for user "intruder"
            2026-12-21 10:15:09.000 UTC [4247] app_backend@hotel_db ERROR:  invalid input syntax for type bigint: "9876543210x"
            """;

    static List<ObjectNode> stored(ServerLogs.Result r) throws Exception {
        List<ObjectNode> out = new ArrayList<>();
        for (ServerLogs.Entry e : r.entries()) out.add(DbValidator.finish(e.mapped(), NOW, e.source()));
        return out;
    }

    @Test
    void readsTheServerLog() throws Exception {
        ServerLogs.Result r = ServerLogs.read("postgres_log", ServerLogs.records(LOG.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC);
        assertEquals(List.of(), r.rejected());
        // DETAIL, "connection received", checkpoint and BEGIN are dropped; STATEMENT joins its ERROR.
        assertEquals(4, r.dropped());
        List<ObjectNode> rows = stored(r);
        assertEquals(7, rows.size());

        ObjectNode audit = rows.get(0);
        assertEquals("pgaudit", audit.get("source").asText());
        assertEquals("SELECT", audit.get("operation").asText());
        assertEquals("public.guests", audit.get("db_table").asText());
        assertEquals("app_backend", audit.get("db_user").asText());
        assertEquals("hotel_db", audit.get("service").asText());
        assertEquals("SELECT * FROM public.guests WHERE email = ?", audit.get("sql_template").asText());
        assertEquals("2026-12-21T10:15:02.123Z", audit.get("logged_at").asText());

        ObjectNode err = rows.get(1);
        assertEquals("postgres_log", err.get("source").asText());
        assertEquals("db_error", err.get("event").asText());
        assertEquals("ERROR", err.get("level").asText());
        assertEquals("INSERT", err.get("operation").asText());
        assertEquals("public.guests", err.get("db_table").asText());
        assertEquals("duplicate key value violates unique constraint \"guests_email_key\"", err.get("message").asText());
        assertTrue(err.get("sql_template").asText().startsWith("INSERT INTO public.guests (email, phone) VALUES (?"));

        ObjectNode slow = rows.get(2);
        assertEquals("db_query", slow.get("event").asText());
        assertEquals(1532, slow.get("duration_ms").asLong());
        assertTrue(slow.get("slow").asBoolean());
        assertEquals("public.bookings", slow.get("db_table").asText());
        assertEquals("public.bookings,public.guests", slow.get("tables").asText());
        assertTrue(slow.get("sql_template").asText().endsWith("WHERE g.phone = ?"), slow.get("sql_template").asText());

        ObjectNode conn = rows.get(3);
        assertEquals("db_connect", conn.get("event").asText());
        assertEquals("connection by app_backend to hotel_db", conn.get("message").asText());

        ObjectNode upd = rows.get(4);
        assertEquals("UPDATE", upd.get("operation").asText());
        assertEquals("UPDATE public.guests SET phone = ? WHERE id = ?", upd.get("sql_template").asText());

        ObjectNode fatal = rows.get(5);
        assertEquals("CONNECT", fatal.get("operation").asText());
        assertEquals("28000", fatal.get("sql_state").asText());
        assertEquals("intruder", fatal.get("db_user").asText());
        assertEquals("2026-12-21T10:15:08Z", fatal.get("logged_at").asText(), "IST is India time");

        assertEquals("invalid input syntax for type bigint: ?", rows.get(6).get("message").asText());

        String all = rows.toString();
        assertFalse(all.contains("priya"), "no email anywhere");
        assertFalse(all.contains("9876543210") || all.contains("9123456789"), "no phone anywhere");
        assertFalse(all.contains("10.0.0.5"), "no client address");
    }

    @Test
    void fluentBitAndVectorRecordsCarryTheSameLines() throws Exception {
        String line = "2026-12-21 10:15:07.000 UTC [4245] app@shop LOG:  statement: DELETE FROM shop.orders WHERE id = 5";
        String fluent = "[{\"date\":1797848107.0,\"log\":" + Json.MAPPER.writeValueAsString(line) + "}]";
        String vector = "{\"message\":" + Json.MAPPER.writeValueAsString(line) + ",\"file\":\"/var/log/postgresql/postgresql.log\",\"host\":\"db1\"}\n";
        for (String body : List.of(fluent, vector, line + "\n")) {
            ServerLogs.Result r = ServerLogs.read("postgres_log", ServerLogs.records(body.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC);
            assertEquals(1, r.entries().size(), body);
            ObjectNode row = stored(r).get(0);
            assertEquals("DELETE", row.get("operation").asText());
            assertEquals("shop.orders", row.get("db_table").asText());
            assertEquals("app", row.get("db_user").asText());
            assertEquals(line, r.entries().get(0).key(), "the fixed id comes from the line itself");
        }
    }

    @Test
    void readsAmazonRdsAndKeyValuePrefixes() throws Exception {
        String rds = "2026-12-21 10:15:02 UTC:10.0.0.5(53412):app@shop:[4242]:LOG:  statement: UPDATE shop.orders SET status = 'paid' WHERE id = 5\n"
                + "2026-12-21 10:15:03 UTC [99]: [3-1] user=report,db=shop,app=psql,client=10.0.0.6 LOG:  statement: DELETE FROM shop.carts WHERE id = 9\n"
                + "2026-12-21 10:15:04.000 UTC [100] LOG:  statement: TRUNCATE shop.sessions\n";
        List<ObjectNode> rows = stored(ServerLogs.read("postgres_log", ServerLogs.records(rds.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC));
        assertEquals(3, rows.size());
        assertEquals("app", rows.get(0).get("db_user").asText());
        assertEquals("shop", rows.get(0).get("service").asText());
        assertEquals("report", rows.get(1).get("db_user").asText());
        assertEquals("shop", rows.get(1).get("service").asText());
        assertTrue(rows.get(2).get("db_user").isNull(), "Docker's default prefix has no user");
        assertEquals("postgres", rows.get(2).get("service").asText());
        assertEquals("TRUNCATE", rows.get(2).get("operation").asText());
        assertFalse(rows.toString().contains("10.0.0."));
    }

    @Test
    void readsJsonlog() throws Exception {
        String rec = "{\"timestamp\":\"2026-12-21 10:15:02.123 UTC\",\"user\":\"app\",\"dbname\":\"shop\",\"pid\":4242,\"remote_host\":\"10.0.0.5\","
                + "\"error_severity\":\"ERROR\",\"state_code\":\"23505\",\"message\":\"duplicate key value violates unique constraint \\\"users_email_key\\\"\","
                + "\"detail\":\"Key (email)=(priya@gmail.com) already exists.\",\"statement\":\"INSERT INTO shop.users (email) VALUES ('priya@gmail.com')\",\"backend_type\":\"client backend\"}";
        String audit = "{\"timestamp\":\"2026-12-21 10:15:03.000 UTC\",\"user\":\"app\",\"dbname\":\"shop\",\"pid\":4242,\"error_severity\":\"LOG\","
                + "\"message\":\"AUDIT: SESSION,7,1,DDL,ALTER TABLE,,,ALTER TABLE shop.users ADD COLUMN aadhaar text,<not logged>\"}";
        // As a file line, and as Fluent Bit sends it without a JSON parser (the line inside "log").
        String body = rec + "\n" + "{\"log\":" + Json.MAPPER.writeValueAsString(audit) + "}\n";
        ServerLogs.Result r = ServerLogs.read("postgres_log", ServerLogs.records(body.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC);
        List<ObjectNode> rows = stored(r);
        assertEquals(2, rows.size());
        assertEquals("23505", rows.get(0).get("sql_state").asText());
        assertEquals("INSERT", rows.get(0).get("operation").asText());
        assertEquals("shop.users", rows.get(0).get("db_table").asText());
        assertEquals("postgres_jsonlog", rows.get(0).get("source_file").asText());
        assertEquals("db_schema_change", rows.get(1).get("event").asText());
        assertEquals("add_column", rows.get(1).get("schema_change").asText());
        assertEquals("aadhaar", rows.get(1).get("schema_column").asText());
        assertEquals("pgaudit", rows.get(1).get("source").asText());
        assertFalse(rows.toString().contains("priya") || rows.toString().contains("10.0.0.5"));
    }

    @Test
    void refusesWhatItCantRead() throws Exception {
        String body = "2026-12-21 10:15:02.123 XYZT [1] a@b LOG:  statement: SELECT 1\n{\"some\":\"json\",\"level\":\"info\"}\nhello\n";
        ServerLogs.Result r = ServerLogs.read("postgres_log", ServerLogs.records(body.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC);
        assertEquals(0, r.entries().size());
        assertEquals(2, r.rejected().size(), r.rejected().toString());
        assertTrue(r.rejected().get(0).reason().contains("log_timezone"));
        assertEquals(1, r.rejected().get(1).index(), "a JSON record with no log line in it");
        assertEquals(1, r.dropped(), "'hello' is not a log line");
    }

    @Test
    void aConnectionRefusedRightAfterItWasAuthorizedIsOneFailedLogin() throws Exception {
        String body = "2026-12-21 04:47:59.658 UTC [91] intruder@hotel_db LOG:  connection authorized: user=intruder database=hotel_db application_name=psql\n"
                + "2026-12-21 04:47:59.658 UTC [91] intruder@hotel_db FATAL:  role \"intruder\" does not exist\n";
        ServerLogs.Result r = ServerLogs.read("postgres_log", ServerLogs.records(body.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC);
        assertEquals(1, r.entries().size());
        assertEquals("db_error", r.entries().get(0).mapped().get("event").asText());
        assertEquals(1, r.dropped());
    }

    @Test
    void anOrphanStatementLineIsDropped() throws Exception {
        String body = "2026-12-21 10:15:03.000 UTC [7] a@b STATEMENT:  SELECT * FROM x WHERE email = 'priya@gmail.com'\n";
        ServerLogs.Result r = ServerLogs.read("pgaudit", ServerLogs.records(body.getBytes(StandardCharsets.UTF_8)), ZoneOffset.UTC);
        assertEquals(0, r.entries().size());
        assertEquals(1, r.dropped());
    }
}
