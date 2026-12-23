package ai.nigrani.logs;

import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ConcurrentSkipListMap;
import java.util.concurrent.atomic.LongAdder;
import java.util.function.DoubleSupplier;

/**
 * The numbers GET /metrics shows, in the Prometheus text format (any monitoring tool can read it; a person can
 * too). Counters only go up; gauges are read when the page is asked for. No library: a map of counters.
 * <pre>
 *   nigrani_lines_accepted_total{client="shopsmart",table="activity_logs"} 44935
 * </pre>
 * Labels are client ids, tables, formats and HTTP statuses: never anything from a log line.
 */
public final class Metrics {

    private record Meta(String help, String type) {}

    private static final Map<String, Meta> META = new ConcurrentHashMap<>();
    /** "name{labels}" -> value, sorted so the page reads the same every time. */
    private static final Map<String, LongAdder> COUNTERS = new ConcurrentSkipListMap<>();
    private static final Map<String, DoubleSupplier> READ = new ConcurrentSkipListMap<>();

    static {
        describe("nigrani_ingest_requests_total", "POST /ingest requests, by answer status", "counter");
        describe("nigrani_ingest_seconds", "Time to answer POST /ingest (sum and count)", "summary");
        describe("nigrani_lines_accepted_total", "Lines checked, masked and confirmed by Kafka, by client and table", "counter");
        describe("nigrani_lines_rejected_total", "Lines refused (with a reason sent back), by client", "counter");
        describe("nigrani_lines_dropped_total", "Raw database log lines read and left out as not activity, by client and format", "counter");
        describe("nigrani_lines_masked_total", "Accepted lines in which personal data was masked, by client", "counter");
        describe("nigrani_kafka_up", "1 when Kafka answers, 0 when not", "gauge");
        describe("nigrani_rows_written_total", "Rows the writer stored in ClickHouse (or files)", "counter");
        describe("nigrani_rows_skipped_total", "Rows the writer found already stored (a replay), so not stored twice", "counter");
        describe("nigrani_write_failures_total", "Failed writes to ClickHouse (each is retried; nothing is lost)", "counter");
        describe("nigrani_writer_lag_rows", "Lines waiting in Kafka for the writer (largest partition)", "gauge");
        describe("nigrani_supabase_lines_total", "Lines fetched from a client's Supabase logs and queued, by client", "counter");
        describe("nigrani_supabase_last_success_seconds", "Seconds since a client's Supabase logs were last fetched", "gauge");
        describe("nigrani_up_seconds", "Seconds since this log service started", "gauge");
        long started = System.currentTimeMillis();
        read("nigrani_up_seconds", () -> (System.currentTimeMillis() - started) / 1000.0);
    }

    private static void describe(String name, String help, String type) {
        META.put(name, new Meta(help, type));
    }

    /** Add {@code n} to a counter. {@code labels}: name, value, name, value… */
    public static void add(String name, long n, String... labels) {
        if (n == 0) return;
        COUNTERS.computeIfAbsent(key(name, labels), k -> new LongAdder()).add(n);
    }

    public static void inc(String name, String... labels) {
        add(name, 1, labels);
    }

    /** A value read when the page is asked for (a gauge, or a counter kept elsewhere). The newest one wins. */
    public static void read(String name, DoubleSupplier value, String... labels) {
        READ.put(key(name, labels), value);
    }

    /** Stop showing a gauge (a client's puller that was stopped). */
    public static void unread(String name, String... labels) {
        READ.remove(key(name, labels));
    }

    /** One counter's value now (for tests); 0 if it was never added to. */
    static long value(String name, String... labels) {
        LongAdder a = COUNTERS.get(key(name, labels));
        return a == null ? 0 : a.sum();
    }

    /** The page: each metric's HELP and TYPE, then its values. */
    public static String render() {
        Map<String, List<String>> byFamily = new java.util.TreeMap<>();
        COUNTERS.forEach((k, v) -> byFamily.computeIfAbsent(family(k), x -> new ArrayList<>()).add(k + " " + v.sum()));
        READ.forEach((k, v) -> {
            double d;
            try {
                d = v.getAsDouble();
            } catch (RuntimeException e) {
                return;                                          // a value that can't be read now is left out
            }
            if (Double.isNaN(d)) return;
            byFamily.computeIfAbsent(family(k), x -> new ArrayList<>()).add(k + " " + number(d));
        });
        StringBuilder out = new StringBuilder();
        byFamily.forEach((family, lines) -> {
            Meta m = META.get(family);
            if (m != null) {
                out.append("# HELP ").append(family).append(' ').append(m.help()).append('\n');
                out.append("# TYPE ").append(family).append(' ').append(m.type()).append('\n');
            }
            lines.stream().sorted().forEach(l -> out.append(l).append('\n'));
        });
        return out.toString();
    }

    /** nigrani_ingest_seconds_sum{…} belongs to nigrani_ingest_seconds. */
    private static String family(String key) {
        String b = base(key);
        if (META.containsKey(b)) return b;
        for (String end : new String[]{"_sum", "_count"}) {
            if (b.endsWith(end) && META.containsKey(b.substring(0, b.length() - end.length()))) return b.substring(0, b.length() - end.length());
        }
        return b;
    }

    private static String key(String name, String... labels) {
        if (labels.length == 0) return name;
        StringBuilder k = new StringBuilder(name).append('{');
        for (int i = 0; i + 1 < labels.length; i += 2) {
            if (i > 0) k.append(',');
            k.append(labels[i]).append("=\"").append(escape(labels[i + 1])).append('"');
        }
        return k.append('}').toString();
    }

    private static String base(String key) {
        int b = key.indexOf('{');
        return b < 0 ? key : key.substring(0, b);
    }

    private static String escape(String v) {
        return v == null ? "" : v.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", "\\n");
    }

    private static String number(double d) {
        return d == Math.rint(d) && Math.abs(d) < 1e15 ? Long.toString((long) d) : String.format(Locale.ROOT, "%.3f", d);
    }

    /** Tests start from nothing. */
    static void reset() {
        COUNTERS.clear();
    }

    private Metrics() {}
}
