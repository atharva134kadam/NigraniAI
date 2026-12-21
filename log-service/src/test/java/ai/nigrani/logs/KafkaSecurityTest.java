package ai.nigrani.logs;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import java.util.Properties;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class KafkaSecurityTest {

    @Test
    void laptopDefaultAddsNothing() {
        assertTrue(KafkaSecurity.apply(new Properties(), Map.of()).isEmpty());
    }

    @Test
    void saslSslWithScramAndOurCa(@TempDir Path dir) throws Exception {
        Path ca = dir.resolve("ca.pem");
        Files.writeString(ca, "-----BEGIN CERTIFICATE-----\n");
        Properties p = KafkaSecurity.apply(new Properties(), Map.of("NIGRANI_KAFKA_SECURITY", "sasl_ssl",
                "NIGRANI_KAFKA_USER", "nigrani", "NIGRANI_KAFKA_PASSWORD", "p\"w", "NIGRANI_KAFKA_CA", ca.toString()));
        assertEquals("SASL_SSL", p.get("security.protocol"));
        assertEquals("SCRAM-SHA-512", p.get("sasl.mechanism"));
        assertEquals("org.apache.kafka.common.security.scram.ScramLoginModule required username=\"nigrani\" password=\"p\\\"w\";", p.get("sasl.jaas.config"));
        assertEquals("PEM", p.get("ssl.truststore.type"));
        assertEquals(ca.toString(), p.get("ssl.truststore.location"));
    }

    @Test
    void saslNeedsAPasswordAndKnownSettings() {
        assertThrows(IllegalArgumentException.class, () -> KafkaSecurity.apply(new Properties(), Map.of("NIGRANI_KAFKA_SECURITY", "SASL_SSL", "NIGRANI_KAFKA_USER", "u")));
        assertThrows(IllegalArgumentException.class, () -> KafkaSecurity.apply(new Properties(), Map.of("NIGRANI_KAFKA_SECURITY", "TLS")));
        assertThrows(IllegalArgumentException.class, () -> KafkaSecurity.apply(new Properties(), Map.of("NIGRANI_KAFKA_SECURITY", "SASL_SSL",
                "NIGRANI_KAFKA_USER", "u", "NIGRANI_KAFKA_PASSWORD", "p", "NIGRANI_KAFKA_SASL_MECHANISM", "GSSAPI")));
        assertThrows(IllegalArgumentException.class, () -> KafkaSecurity.apply(new Properties(), Map.of("NIGRANI_KAFKA_SECURITY", "SSL", "NIGRANI_KAFKA_CA", "/no/such/ca.pem")));
    }

    static Config cfg(String chPassword, int keepDays) {
        return new Config("k:9094", "t", 3, 8095, Path.of("c"), Path.of("o"), "clickhouse", "http://ch:8123", "nigrani", chPassword,
                Path.of("a"), true, 90, keepDays);
    }

    @Test
    void productionCheckListsLaptopSettings() {
        Map<String, String> env = new HashMap<>(Map.of("NIGRANI_PRODUCTION", "1"));
        List<String> problems = KafkaSecurity.productionProblems(cfg("nigrani-local", 400), env);
        assertEquals(3, problems.size(), problems.toString());

        env.putAll(Map.of("NIGRANI_KAFKA_SECURITY", "SASL_SSL", "NIGRANI_METRICS_TOKEN", "0123456789abcdef0123"));
        assertTrue(KafkaSecurity.productionProblems(cfg("a-long-random-password-123", 400), env).isEmpty());
        assertEquals(1, KafkaSecurity.productionProblems(cfg("short", 400), env).size());
    }

    @Test
    void noCheckOffProduction() {
        assertFalse(!KafkaSecurity.productionProblems(cfg("nigrani-local", 400), Map.of()).isEmpty());
    }
}
