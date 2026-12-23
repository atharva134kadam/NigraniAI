package ai.nigrani.logs;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;
import java.util.TreeSet;
import java.util.function.Consumer;
import java.util.function.Function;

/**
 * Keeps one Supabase log puller running for each switched-on client with a "supabase" block whose token is set,
 * and follows the client list as it changes (ClientStore.onChange): a new client's puller starts, a removed or
 * switched-off client's puller stops, and a client whose settings changed gets a fresh puller. No restart needed.
 * <p>
 * A stopped puller is waited for before a new one starts for the same client, so two never write the same
 * client's state file at once. Tokens come from the environment variable each block names, read when the
 * puller starts.
 */
public final class Pullers implements Consumer<ClientRegistry>, AutoCloseable {
    private static final Logger LOG = LoggerFactory.getLogger(Pullers.class);

    /** What a running puller needs to offer: run on its thread, and stop when asked. */
    public interface Job extends Runnable {
        void stop();

        /** When it last fetched without an error, or null. */
        default java.time.Instant lastSuccess() { return null; }

        /** Its last error, or null after a good fetch. */
        default String lastError() { return null; }

        /** Lines it has queued since it started. */
        default long lines() { return 0; }
    }

    /** Makes the puller for one client (the real one: SupabasePuller; tests pass a fake). */
    public interface Factory {
        Job make(String clientId, SupabasePuller.Settings settings, String token) throws Exception;
    }

    private record Running(SupabasePuller.Settings settings, String token, Job job, Thread thread) {}

    private final Factory factory;
    private final Function<String, String> env;
    private final long joinMillis;
    private final Map<String, Running> running = new HashMap<>();
    private final Set<String> warnedNoToken = new HashSet<>();
    private final Set<String> noToken = new HashSet<>();

    public Pullers(Factory factory, Function<String, String> env) {
        this(factory, env, 30_000);
    }

    Pullers(Factory factory, Function<String, String> env, long joinMillis) {
        this.factory = factory;
        this.env = env;
        this.joinMillis = joinMillis;
    }

    /** Bring the running pullers in line with {@code reg}. */
    @Override
    public synchronized void accept(ClientRegistry reg) {
        Map<String, SupabasePuller.Settings> want = new HashMap<>();
        Map<String, String> tokens = new HashMap<>();
        noToken.clear();
        for (ClientRegistry.Client c : reg.all()) {
            if (c.supabase == null || !c.enabled) continue;
            String token = env.apply(c.supabase.tokenEnv());
            if (token == null || token.isBlank()) {
                if (warnedNoToken.add(c.id + "/" + c.supabase.tokenEnv())) {
                    LOG.warn("supabase {}: {} is not set (environment or secrets folder), so its Supabase logs are not fetched yet", c.id, c.supabase.tokenEnv());
                }
                noToken.add(c.id);
                continue;
            }
            want.put(c.id, c.supabase);
            tokens.put(c.id, token.trim());
        }
        for (String id : new TreeSet<>(running.keySet())) {
            Running r = running.get(id);
            if (r.settings.equals(want.get(id)) && r.token.equals(tokens.get(id))) continue;
            r.job.stop();
            try {
                r.thread.join(joinMillis);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
            if (r.thread.isAlive()) {
                LOG.warn("supabase {}: the old puller is still finishing; the change applies at the next check", id);
                continue;
            }
            running.remove(id);
            LOG.info("supabase {}: puller stopped ({})", id, want.containsKey(id) ? "settings changed" : "client removed or switched off");
            if (!want.containsKey(id)) {
                Metrics.unread("nigrani_supabase_lines_total", "client", id);
                Metrics.unread("nigrani_supabase_last_success_seconds", "client", id);
            }
        }
        for (Map.Entry<String, SupabasePuller.Settings> e : want.entrySet()) {
            String id = e.getKey();
            if (running.containsKey(id)) continue;
            SupabasePuller.Settings s = e.getValue();
            Job job;
            try {
                job = factory.make(id, s, tokens.get(id));
            } catch (Exception ex) {
                LOG.error("supabase {}: the puller could not start ({}); tried again at the next change", id, ex.getMessage());
                continue;
            }
            Thread t = new Thread(job, "supabase-" + id);
            t.setDaemon(false);
            t.start();
            running.put(id, new Running(s, tokens.get(id), job, t));
            LOG.info("supabase {}: fetching {} logs of project {} every {} s", id, s.kinds(), s.projectRef(), s.everySeconds());
        }
    }

    /**
     * What the dashboard may show about one client's puller: whether its token is found, whether it runs, when it
     * last fetched, its last error and how many lines it queued. Never the token.
     */
    public synchronized Map<String, Object> info(String id) {
        Map<String, Object> m = new java.util.LinkedHashMap<>();
        Running r = running.get(id);
        m.put("token_set", r != null || !noToken.contains(id));
        m.put("running", r != null);
        m.put("last_success", r == null || r.job.lastSuccess() == null ? null : r.job.lastSuccess().toString());
        m.put("last_error", r == null ? null : r.job.lastError());
        m.put("lines", r == null ? 0 : r.job.lines());
        return m;
    }

    /** How many pullers run now. */
    public synchronized int count() {
        return running.size();
    }

    /** The clients whose pullers run now (for tests). */
    synchronized Set<String> clients() {
        return new TreeSet<>(running.keySet());
    }

    /** Stop every puller (on shutdown). */
    @Override
    public synchronized void close() {
        running.values().forEach(r -> r.job.stop());
        for (Running r : running.values()) {
            try {
                r.thread.join(joinMillis);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
        running.clear();
    }
}
