package ai.nigrani.logs;

import org.junit.jupiter.api.Test;

import java.util.Set;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

class PiiMaskerTest {

    /** A synthetic Aadhaar-shaped number that passes the Verhoeff check (never a real one). */
    static String syntheticAadhaar() {
        for (int d = 0; d <= 9; d++) {
            String n = "23456789012" + d;
            if (PiiMasker.verhoeffOk(n)) return n;
        }
        throw new AssertionError("no check digit found");
    }

    private static void masks(String text, String token, String kind) {
        PiiMasker.Result r = PiiMasker.mask(text);
        assertTrue(r.text().contains(token), () -> "expected " + token + " in: " + r.text());
        assertTrue(r.kinds().contains(kind), () -> "expected kind " + kind + " in " + r.kinds());
    }

    private static void keeps(String text) {
        PiiMasker.Result r = PiiMasker.mask(text);
        assertEquals(text, r.text(), () -> "should not be masked, got: " + r.text());
        assertTrue(r.kinds().isEmpty());
    }

    @Test
    void masksPersonalData() {
        masks("order placed by rahul.verma@gmail.com", "[EMAIL]", "email");
        masks("call back on 9876543210 today", "[PHONE]", "phone");
        masks("call back on +91 98765 43210 today", "[PHONE]", "phone");
        masks("paid with card 4111 1111 1111 1111", "[CARD]", "card");
        masks("aadhaar " + syntheticAadhaar() + " verified", "[AADHAAR]", "aadhaar");
        masks("PAN ABCPE1234F on file", "[PAN]", "pan");
        masks("refund to rahul@okicici", "[UPI]", "upi");
        masks("branch HDFC0001234", "[IFSC]", "ifsc");
        masks("login from 49.36.120.15", "[IP]", "ip");
        masks("token eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTYifQ.abcdefghijk_lmnop", "[JWT]", "jwt");
    }

    @Test
    void leavesLookalikesAlone() {
        keeps("timestamp=1732512345678 done");                 // epoch milliseconds, not a card
        keeps("request took 9876543210 ns");                    // context: duration
        keeps("trace 550e8400-e29b-41d4-a716-446655440000");    // a UUID
        keeps("{\"orderId\": \"9876543210\"}");                 // a non-personal JSON key
        keeps("sha 4f2a9c1e5b7d4e8a9c217d4e5f6a8b90c1d2e3f4");  // a hash
        keeps("test user user@example.com");                    // reserved test domain
        keeps("db at 192.168.1.10 and 10.0.0.4");               // private addresses
        keeps("HHH000247: ErrorCode: 0, SQLState: 42703");       // ShopSmart's real error line
        keeps("version 2.17.2 on port 8091");
    }

    @Test
    void contextOnlyCountsRightBeforeTheNumber() {
        // real ShopSmart request lines with personal data appended: the earlier "durationMs" must not hide it
        masks("method=GET path=/products/search status=200 durationMs=265 callback 9822012345", "[PHONE]", "phone");
        masks("Running the evict task with compensationTime 14ms card 4111 1111 1111 1111", "[CARD]", "card");
        keeps("status=200 durationMs=9822012345");
        keeps("orderId: 9822012345 shipped");
    }

    @Test
    void reportsEveryKindFound() {
        PiiMasker.Result r = PiiMasker.mask("a@gmail.com and 9876543210");
        assertEquals("[EMAIL] and [PHONE]", r.text());
        assertEquals(Set.of("email", "phone"), r.kinds());
    }

    @Test
    void masksInsideNestedJson() throws Exception {
        var tree = Json.MAPPER.readTree("{\"user\":{\"email\":\"priya@gmail.com\"},\"tags\":[\"9876543210\",\"ok\"],\"count\":3}");
        Set<String> kinds = PiiMasker.maskTree(tree);
        assertEquals(Set.of("email", "phone"), kinds);
        assertEquals("[EMAIL]", tree.at("/user/email").asText());
        assertEquals("[PHONE]", tree.at("/tags/0").asText());
        assertFalse(tree.toString().contains("priya"));
    }

    @Test
    void checksums() {
        assertTrue(PiiMasker.luhnOk("4111111111111111"));
        assertFalse(PiiMasker.luhnOk("4111111111111112"));
        assertTrue(PiiMasker.gstinOk("27AAPFU0939F1ZV"));
        assertFalse(PiiMasker.gstinOk("27AAPFU0939F1ZA"));
        assertTrue(PiiMasker.publicIp("8.8.8.8"));
        assertFalse(PiiMasker.publicIp("172.20.1.1"));
    }
}
