package ai.nigrani.logs;

import java.security.SecureRandom;
import java.time.Instant;
import java.util.UUID;

/** Log ids: "ls-" + a UUIDv7 (time-ordered, so ids sort by arrival). Made once, when a line is accepted. */
public final class Ids {
    private static final SecureRandom RANDOM = new SecureRandom();

    public static String newLogId(Instant at) {
        return "ls-" + uuid7(at.toEpochMilli());
    }

    static UUID uuid7(long millis) {
        long randA = RANDOM.nextInt(1 << 12);
        long msb = (millis & 0xFFFF_FFFF_FFFFL) << 16 | 0x7000L | randA;
        long lsb = (RANDOM.nextLong() & 0x3FFF_FFFF_FFFF_FFFFL) | 0x8000_0000_0000_0000L;
        return new UUID(msb, lsb);
    }

    private Ids() {}

    /**
     * A log id that is the same every time the same line arrives (a Supabase row, a server-log line a shipper
     * resends), so it is stored once: "ls-" + a name-based UUID of client, source and the line's own key.
     */
    public static String fixed(String clientId, String source, String key) {
        return "ls-" + UUID.nameUUIDFromBytes((clientId + "|" + source + "|" + key).getBytes(java.nio.charset.StandardCharsets.UTF_8));
    }
}
