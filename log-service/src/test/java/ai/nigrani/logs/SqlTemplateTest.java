package ai.nigrani.logs;

import org.junit.jupiter.api.Test;

import static ai.nigrani.logs.SqlTemplate.Dialect.MYSQL;
import static ai.nigrani.logs.SqlTemplate.Dialect.POSTGRES;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertNull;

class SqlTemplateTest {

    private static String pg(String sql) {
        return SqlTemplate.of(sql, POSTGRES);
    }

    @Test
    void replacesEveryValue() {
        assertEquals("SELECT * FROM guests WHERE phone = ? AND age > ? AND score < ?",
                pg("SELECT * FROM guests WHERE phone = '9876543210' AND age > 30 AND score < 4.5"));
        assertEquals("UPDATE bookings SET note = ? WHERE id = ?", pg("UPDATE bookings SET note = 'it''s Asha' WHERE id = $1"));
        assertEquals("SELECT ?, ?, ?", pg("SELECT E'a\\'b', x'1F', 1e-3"));
        assertEquals("INSERT INTO t (a) VALUES (?)", pg("INSERT INTO t (a) VALUES ($body$ asha.patil@gmail.com $body$)"));
        assertEquals("SELECT * FROM t WHERE a = ? AND b = ?", pg("SELECT * FROM t WHERE a = :email AND b = 0xFF"));
        assertEquals("SELECT ?::date", pg("SELECT '2027-01-19'::date"));
    }

    @Test
    void groupsListsOfValues() {
        assertEquals("SELECT * FROM t WHERE id IN (?)", pg("SELECT * FROM t WHERE id IN (1, 2, 3)"));
        assertEquals("INSERT INTO t (a, b) VALUES (?)", pg("INSERT INTO t (a, b) VALUES ('x', 1), ('y', 2)"));
    }

    @Test
    void keepsNamesAndRemovesComments() {
        assertEquals("SELECT col1, \"Order 2\", t2.x FROM public.t2 WHERE id = ?",
                pg("SELECT col1, \"Order 2\", t2.x FROM public.t2 /* asha@x.in */ WHERE id = 7 -- 9876543210"));
        assertEquals("ALTER TABLE public.guests ADD COLUMN passport_no varchar(?)",
                pg("ALTER TABLE public.guests ADD COLUMN passport_no varchar(20)"));
        assertEquals("SELECT x::text FROM t", pg("SELECT x::text FROM t"));
        assertEquals("SELECT 1st_col FROM t LIMIT ?", pg("SELECT 1st_col FROM t LIMIT 10"));
    }

    @Test
    void mysqlDoubleQuotesAreStrings() {
        assertEquals("SELECT * FROM `users` WHERE email = ? AND id = ?",
                SqlTemplate.of("SELECT * FROM `users` WHERE email = \"asha@x.in\" AND id = @uid", MYSQL));
        assertEquals("DELETE FROM p WHERE n = ?", SqlTemplate.of("DELETE FROM p WHERE n = 'O\\'Brien'", MYSQL));
        assertEquals("SELECT @@version", SqlTemplate.of("SELECT @@version # note", MYSQL));
    }

    @Test
    void unreadableStatementsKeepNothing() {
        assertNull(pg("SELECT * FROM t WHERE name = 'unclosed"));
        assertNull(pg("SELECT 1 /* never closed"));
        assertNull(pg("   "));
    }

    @Test
    void sameStatementSameFingerprint() {
        String a = pg("SELECT * FROM public.guests WHERE id = 812"), b = pg("SELECT  *  FROM public.guests\n WHERE id = 5");
        assertEquals(a, b);
        assertEquals("fc091ac42582cbe5", SqlTemplate.fingerprint(a), "matches the C9 example");
    }

    @Test
    void namesTheTablesAStatementTouches() {
        assertEquals(java.util.List.of("public.bookings", "public.guests"), SqlTemplate.tables("SELECT * FROM public.bookings b JOIN public.guests g ON g.id = b.guest_id"));
        assertEquals(java.util.List.of("orders"), SqlTemplate.tables("INSERT INTO `orders` (a) VALUES (?) ON DUPLICATE KEY UPDATE a = ?"));
        assertEquals(java.util.List.of("public.guests"), SqlTemplate.tables("INSERT INTO \"public\".\"guests\" (a) VALUES (?) ON CONFLICT (a) DO UPDATE SET a = ?"));
        assertEquals(java.util.List.of("shop.sessions"), SqlTemplate.tables("TRUNCATE TABLE shop.sessions"));
        assertEquals(java.util.List.of("public.guests"), SqlTemplate.tables("SELECT EXTRACT(YEAR FROM created_at) FROM public.guests WHERE a IS DISTINCT FROM b"));
        assertEquals(java.util.List.of("x"), SqlTemplate.tables("CREATE TABLE IF NOT EXISTS x (id int)"));
        assertEquals(java.util.List.of(), SqlTemplate.tables("SELECT ?"));
        assertEquals(java.util.List.of("t"), SqlTemplate.tables("UPDATE t SET a = ? WHERE id IN (SELECT id FROM t FOR UPDATE)"));
    }
}
