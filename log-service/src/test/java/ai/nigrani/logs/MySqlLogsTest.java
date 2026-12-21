package ai.nigrani.logs;

import com.fasterxml.jackson.databind.node.ObjectNode;
import org.junit.jupiter.api.Test;

import java.nio.charset.StandardCharsets;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class MySqlLogsTest {

    static List<ObjectNode> stored(ServerLogs.Result r) throws Exception {
        List<ObjectNode> out = new ArrayList<>();
        for (ServerLogs.Entry e : r.entries()) out.add(DbValidator.finish(e.mapped(), PostgresLogTest.NOW, e.source(), SqlTemplate.Dialect.MYSQL));
        return out;
    }

    static ServerLogs.Result read(String format, String body, java.time.ZoneId zone) throws Exception {
        return ServerLogs.read(format, ServerLogs.records(body.getBytes(StandardCharsets.UTF_8)), zone);
    }

    /** MariaDB server_audit (also Amazon RDS for MySQL / MariaDB), server time India. */
    static final String SERVER_AUDIT = """
            20261221 15:45:02,db1,app,10.0.0.5,12,0,CONNECT,shop,,0
            20261221 15:45:02,db1,app,10.0.0.5,12,345,QUERY,shop,'SELECT * FROM customers WHERE email = \\'priya@gmail.com\\'',0
            20261221 15:45:03,db1,app,10.0.0.5,12,346,QUERY,shop,'SET NAMES utf8mb4',0
            20261221 15:45:03,db1,app,10.0.0.5,12,347,READ,shop,customers,
            20261221 15:45:04,db1,app,10.0.0.5,12,348,QUERY,shop,'ALTER TABLE `customers` ADD COLUMN `aadhaar` VARCHAR(12)',0
            20261221 15:45:05,db1,app,10.0.0.5,12,349,QUERY,shop,'INSERT INTO orders (phone, note) VALUES (\\'9876543210\\', "call, then mail")',1062
            20261221 15:45:06,db1,intruder,10.0.0.9,13,0,FAILED_CONNECT,,,1045
            20261221 15:45:07,db1,app,10.0.0.5,12,0,DISCONNECT,shop,,0
            """;

    @Test
    void readsServerAudit() throws Exception {
        ServerLogs.Result r = read("mysql_audit", SERVER_AUDIT, ZoneOffset.ofHoursMinutes(5, 30));
        assertEquals(List.of(), r.rejected());
        assertEquals(3, r.dropped(), "SET, the READ table event and DISCONNECT");
        List<ObjectNode> rows = stored(r);
        assertEquals(5, rows.size());

        assertEquals("db_connect", rows.get(0).get("event").asText());
        assertEquals("2026-12-21T10:15:02Z", rows.get(0).get("logged_at").asText(), "?tz=+05:30");
        assertEquals("mysql_audit", rows.get(0).get("source").asText());

        ObjectNode sel = rows.get(1);
        assertEquals("SELECT", sel.get("operation").asText());
        assertEquals("customers", sel.get("db_table").asText());
        assertEquals("shop", sel.get("service").asText());
        assertEquals("SELECT * FROM customers WHERE email = ?", sel.get("sql_template").asText());

        ObjectNode ddl = rows.get(2);
        assertEquals("db_schema_change", ddl.get("event").asText());
        assertEquals("add_column", ddl.get("schema_change").asText());
        assertEquals("aadhaar", ddl.get("schema_column").asText());
        assertEquals("customers", ddl.get("db_table").asText());

        ObjectNode failed = rows.get(3);
        assertEquals("db_error", failed.get("event").asText());
        assertEquals("error", failed.get("status").asText());
        assertEquals(1062, failed.get("details").get("mysql_error").asInt());
        assertEquals("INSERT INTO orders (phone, note) VALUES (?)", failed.get("sql_template").asText(), "MySQL \"strings\" are values too");

        ObjectNode login = rows.get(4);
        assertEquals("CONNECT", login.get("operation").asText());
        assertEquals("28000", login.get("sql_state").asText());
        assertEquals("WARN", login.get("level").asText());
        assertEquals("intruder", login.get("db_user").asText());

        String all = rows.toString();
        assertFalse(all.contains("priya") || all.contains("9876543210") || all.contains("10.0.0."));
    }

    @Test
    void readsPerconaAndEnterpriseJson() throws Exception {
        String percona = "{\"audit_record\":{\"name\":\"Query\",\"record\":\"1_2026-12-21T10:15:02\",\"timestamp\":\"2026-12-21T10:15:02 UTC\",\"command_class\":\"select\","
                + "\"connection_id\":\"9\",\"status\":0,\"sqltext\":\"SELECT name FROM shop.customers WHERE phone='9876543210'\",\"user\":\"app[app] @ localhost []\","
                + "\"host\":\"localhost\",\"os_user\":\"\",\"ip\":\"10.0.0.5\",\"db\":\"shop\"}}";
        String quit = "{\"audit_record\":{\"name\":\"Quit\",\"timestamp\":\"2026-12-21T10:15:03Z\",\"user\":\"app[app] @ localhost []\",\"status\":0}}";
        String enterprise = "{ \"timestamp\": \"2026-12-21 10:15:04\", \"id\": 1, \"class\": \"general\", \"event\": \"status\", \"connection_id\": 9,"
                + " \"account\": { \"user\": \"app\", \"host\": \"localhost\" }, \"login\": { \"user\": \"app\", \"os\": \"\", \"ip\": \"10.0.0.5\", \"proxy\": \"\" },"
                + " \"general_data\": { \"command\": \"Query\", \"sql_command\": \"delete\", \"query\": \"DELETE FROM shop.customers WHERE id = 7\", \"status\": 0 } },";
        String connect = "{\"timestamp\":\"2026-12-21 10:15:05\",\"class\":\"connection\",\"event\":\"connect\",\"account\":{\"user\":\"bad\",\"host\":\"x\"},"
                + "\"connection_data\":{\"connection_type\":\"tcp/ip\",\"status\":1045,\"db\":\"shop\"}}";
        ServerLogs.Result r = read("mysql_audit", String.join("\n", percona, quit, enterprise, connect), ZoneOffset.UTC);
        assertEquals(List.of(), r.rejected());
        assertEquals(1, r.dropped());
        List<ObjectNode> rows = stored(r);
        assertEquals(3, rows.size());
        assertEquals("app", rows.get(0).get("db_user").asText());
        assertEquals("shop.customers", rows.get(0).get("db_table").asText());
        assertEquals("SELECT name FROM shop.customers WHERE phone=?", rows.get(0).get("sql_template").asText());
        assertEquals("DELETE", rows.get(1).get("operation").asText());
        assertEquals("2026-12-21T10:15:04Z", rows.get(1).get("logged_at").asText());
        assertEquals("db_error", rows.get(2).get("event").asText());
        assertEquals("CONNECT", rows.get(2).get("operation").asText());
        assertFalse(rows.toString().contains("9876543210") || rows.toString().contains("10.0.0.5"));
    }

    static final String SLOW_LOG_MYSQL8 = """
            /usr/sbin/mysqld, Version: 8.4.0 (MySQL Community Server - GPL). started with:
            Tcp port: 3306  Unix socket: /var/run/mysqld/mysqld.sock
            Time                 Id Command    Argument
            # Time: 2026-12-21T10:15:02.123456Z
            # User@Host: app[app] @ localhost [127.0.0.1]  Id:    12
            # Query_time: 2.000123  Lock_time: 0.000010 Rows_sent: 1  Rows_examined: 100000
            use shop;
            SET timestamp=1797848102;
            SELECT * FROM customers
            WHERE email = 'priya@gmail.com';
            """;

    static final String SLOW_LOG_MARIADB = """
            # Time: 261221 10:15:03
            # User@Host: app[app] @ localhost []
            # Thread_id: 8  Schema: shop  QC_hit: No
            # Query_time: 0.500000  Lock_time: 0.000100  Rows_sent: 0  Rows_examined: 3
            # Rows_affected: 3  Bytes_sent: 52
            SET timestamp=1797848103;
            UPDATE customers SET phone = '9876543210' WHERE id IN (1,2,3);
            # User@Host: report[report] @ localhost []
            # Query_time: 1.000000  Lock_time: 0.000100  Rows_sent: 10  Rows_examined: 10
            SELECT id FROM orders;
            """;

    @Test
    void readsTheSlowLogWholeOrLineByLine() throws Exception {
        List<ObjectNode> rows = stored(read("mysql_log", SLOW_LOG_MYSQL8 + SLOW_LOG_MARIADB, ZoneOffset.UTC));
        assertEquals(3, rows.size(), rows.toString());
        ObjectNode a = rows.get(0);
        assertEquals("2026-12-21T10:15:02Z", a.get("logged_at").asText());
        assertEquals(2000, a.get("duration_ms").asLong());
        assertTrue(a.get("slow").asBoolean());
        assertEquals(1, a.get("row_count").asLong());
        assertEquals(100000, a.get("details").get("rows_examined").asLong());
        assertEquals("shop", a.get("service").asText());
        assertEquals("customers", a.get("db_table").asText());
        assertEquals("SELECT * FROM customers WHERE email = ?", a.get("sql_template").asText());
        assertEquals("mysql_slow_log", a.get("source_file").asText());

        ObjectNode b = rows.get(1);
        assertEquals("UPDATE", b.get("operation").asText());
        assertEquals(3, b.get("row_count").asLong(), "Rows_affected for writes");
        assertEquals("shop", b.get("service").asText(), "MariaDB's Schema:");
        assertEquals("UPDATE customers SET phone = ? WHERE id IN (?)", b.get("sql_template").asText());

        ObjectNode c = rows.get(2);
        assertEquals("report", c.get("db_user").asText());
        assertEquals("2026-12-21T10:15:03Z", c.get("logged_at").asText(), "MariaDB writes # Time once per second");
        assertFalse(rows.toString().contains("priya") || rows.toString().contains("9876543210"));

        // Fluent Bit without a multiline parser sends each line as its own record: same result.
        StringBuilder sep = new StringBuilder("[");
        for (String line : SLOW_LOG_MYSQL8.split("\n")) sep.append(sep.length() > 1 ? "," : "").append("{\"log\":").append(Json.MAPPER.writeValueAsString(line)).append('}');
        List<ObjectNode> again = stored(read("mysql_log", sep.append(']').toString(), ZoneOffset.UTC));
        assertEquals(1, again.size());
        assertEquals(a.get("sql_template"), again.get(0).get("sql_template"));
    }

    @Test
    void readsTheErrorLog() throws Exception {
        String log = """
                2026-12-21T10:15:02.123456Z 0 [System] [MY-010931] [Server] /usr/sbin/mysqld: ready for connections.
                2026-12-21T10:15:03.000000Z 15 [Note] [MY-010926] [Server] Access denied for user 'intruder'@'10.0.0.9' (using password: YES)
                2026-12-21 10:15:04 0 [Warning] Access denied for user 'root'@'localhost' to database 'shop'
                2026-12-21T10:15:05.000000Z 0 [ERROR] [MY-012592] [InnoDB] Operating system error number 2 in a file operation.
                2026-12-21 10:15:06 0 [Note] InnoDB: Buffer pool(s) load completed
                2026-12-21  4:46:14 0 [Warning] Access denied for user 'nobody'@'localhost' (using password: YES)
                """;
        ServerLogs.Result r = read("mysql_log", log, ZoneOffset.UTC);
        assertEquals(2, r.dropped());
        List<ObjectNode> rows = stored(r);
        assertEquals(4, rows.size());
        assertEquals("2026-12-21T04:46:14Z", rows.get(3).get("logged_at").asText(), "MariaDB's one-digit hour");
        assertEquals("intruder", rows.get(0).get("db_user").asText());
        assertEquals("28000", rows.get(0).get("sql_state").asText());
        assertEquals("MY-010926", rows.get(0).get("details").get("mysql_code").asText());
        assertEquals("42000", rows.get(1).get("sql_state").asText());
        assertEquals("shop", rows.get(1).get("service").asText());
        assertEquals("db_error", rows.get(2).get("event").asText());
        assertEquals("ERROR", rows.get(2).get("level").asText());
        assertFalse(rows.toString().contains("10.0.0.9"));
    }

    @Test
    void csvKeepsQuotedCommasAndEscapes() {
        assertEquals(List.of("a", "it's, here", "", "x"), MySqlLogs.csv("a,'it\\'s, here',,x"));
        assertEquals("app", MySqlLogs.accountUser("app[app] @ localhost [10.0.0.5]"));
        assertEquals("app", MySqlLogs.accountUser("app"));
    }
}
