package ai.nigrani.logs;

import java.nio.file.Files;
import java.nio.file.Path;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Properties;

/**
 * How the log service signs in to Kafka. On a laptop: nothing (PLAINTEXT on localhost). In production: TLS plus a
 * user name and password (SASL_SSL), so nobody on the network can read the logs or write fake ones.
 * <pre>
 *   NIGRANI_KAFKA_SECURITY        PLAINTEXT (default) | SASL_SSL | SSL | SASL_PLAINTEXT
 *   NIGRANI_KAFKA_SASL_MECHANISM  SCRAM-SHA-512 (default) | SCRAM-SHA-256 | PLAIN
 *   NIGRANI_KAFKA_USER / NIGRANI_KAFKA_PASSWORD
 *   NIGRANI_KAFKA_CA              PEM file of the certificate authority that signed Kafka's certificate
 *                                 (not needed when Kafka's certificate is signed by a public authority)
 * </pre>
 * Also the production check: with NIGRANI_PRODUCTION=1 the service refuses to start on settings that are only fine
 * on a laptop.
 */
public final class KafkaSecurity {

    static final String LOCAL_CLICKHOUSE_PASSWORD = "nigrani-local";

    private KafkaSecurity() {}

    /** Add the sign-in settings to a producer, consumer or admin client. */
    public static Properties apply(Properties p) {
        return apply(p, System.getenv());
    }

    static Properties apply(Properties p, Map<String, String> env) {
        String protocol = get(env, "NIGRANI_KAFKA_SECURITY", "PLAINTEXT").toUpperCase();
        switch (protocol) {
            case "PLAINTEXT" -> {
                return p;
            }
            case "SSL", "SASL_SSL", "SASL_PLAINTEXT" -> p.put("security.protocol", protocol);
            default -> throw new IllegalArgumentException("NIGRANI_KAFKA_SECURITY must be PLAINTEXT, SSL, SASL_SSL or SASL_PLAINTEXT (got " + protocol + ")");
        }
        if (protocol.startsWith("SASL")) {
            String mech = get(env, "NIGRANI_KAFKA_SASL_MECHANISM", "SCRAM-SHA-512").toUpperCase();
            String module = switch (mech) {
                case "PLAIN" -> "org.apache.kafka.common.security.plain.PlainLoginModule";
                case "SCRAM-SHA-256", "SCRAM-SHA-512" -> "org.apache.kafka.common.security.scram.ScramLoginModule";
                default -> throw new IllegalArgumentException("NIGRANI_KAFKA_SASL_MECHANISM must be SCRAM-SHA-512, SCRAM-SHA-256 or PLAIN (got " + mech + ")");
            };
            String user = get(env, "NIGRANI_KAFKA_USER", ""), pass = get(env, "NIGRANI_KAFKA_PASSWORD", "");
            if (user.isEmpty() || pass.isEmpty()) {
                throw new IllegalArgumentException("NIGRANI_KAFKA_SECURITY=" + protocol + " needs NIGRANI_KAFKA_USER and NIGRANI_KAFKA_PASSWORD");
            }
            p.put("sasl.mechanism", mech);
            p.put("sasl.jaas.config", module + " required username=\"" + quote(user) + "\" password=\"" + quote(pass) + "\";");
        }
        String ca = get(env, "NIGRANI_KAFKA_CA", "");
        if (!ca.isEmpty() && !protocol.equals("SASL_PLAINTEXT")) {
            if (!Files.isReadable(Path.of(ca))) throw new IllegalArgumentException("NIGRANI_KAFKA_CA: cannot read " + ca);
            p.put("ssl.truststore.type", "PEM");
            p.put("ssl.truststore.location", ca);
        }
        return p;
    }

    /**
     * With NIGRANI_PRODUCTION=1: the list of laptop-only settings still in use (empty = fine to start). Without it:
     * always empty.
     */
    static List<String> productionProblems(Config cfg, Map<String, String> env) {
        List<String> out = new ArrayList<>();
        String prod = get(env, "NIGRANI_PRODUCTION", "");
        if (!(prod.equals("1") || prod.equalsIgnoreCase("true") || prod.equalsIgnoreCase("yes"))) return out;
        String protocol = get(env, "NIGRANI_KAFKA_SECURITY", "PLAINTEXT").toUpperCase();
        if (!protocol.equals("SASL_SSL") && !protocol.equals("SSL")) {
            out.add("Kafka is not encrypted: set NIGRANI_KAFKA_SECURITY=SASL_SSL with NIGRANI_KAFKA_USER, NIGRANI_KAFKA_PASSWORD and NIGRANI_KAFKA_CA");
        }
        if (cfg.sink().equals("clickhouse")) {
            String pw = cfg.clickhousePassword();
            if (pw == null || pw.equals(LOCAL_CLICKHOUSE_PASSWORD) || pw.length() < 16) {
                out.add("ClickHouse uses the laptop password: set NIGRANI_CLICKHOUSE_PASSWORD to a random one of 16+ characters");
            }
        }
        if (get(env, "NIGRANI_METRICS_TOKEN", "").length() < 16) {
            out.add("NIGRANI_METRICS_TOKEN is missing or shorter than 16 characters");
        }
        if (cfg.archiveKeepDays() < 365) {
            out.add("NIGRANI_ARCHIVE_KEEP_DAYS is below 365");
        }
        return out;
    }

    /** Stop the service when NIGRANI_PRODUCTION=1 and a laptop-only setting is still in use. */
    public static void checkProduction(Config cfg) {
        List<String> problems = productionProblems(cfg, System.getenv());
        if (!problems.isEmpty()) {
            throw new IllegalStateException("NIGRANI_PRODUCTION=1 but:\n  - " + String.join("\n  - ", problems));
        }
    }

    private static String quote(String s) {
        return s.replace("\\", "\\\\").replace("\"", "\\\"");
    }

    private static String get(Map<String, String> env, String name, String fallback) {
        String v = env.get(name);
        return v == null || v.isBlank() ? fallback : v.trim();
    }
}
