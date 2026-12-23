package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;
import io.javalin.Javalin;
import io.javalin.http.Context;
import io.javalin.http.Handler;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Lets the NigraniAI dashboard add and manage log clients while the service runs (the setup wizard's Activate),
 * so nobody runs keygen, edits clients.json or restarts anything. Server to server only:
 * <ul>
 *   <li>its own port, NIGRANI_ADMIN_PORT (default 8096), on NIGRANI_ADMIN_HOST (default 127.0.0.1): never the
 *       public /ingest port;</li>
 *   <li>every request needs {@code Authorization: Bearer <NIGRANI_ADMIN_TOKEN>} (32+ characters); without the
 *       token set, the admin API does not start;</li>
 *   <li>a new key is in the reply once and nowhere else: not in clients.json, not in this service's log.</li>
 * </ul>
 * <pre>
 *   GET  /admin/clients                  every client (no keys, no hashes)
 *   GET  /admin/clients/{id}             one client
 *   PUT  /admin/clients/{id}             {"mapping": {…log-mapping.json…}, "rate_limit_per_sec"?: n,
 *                                         "supabase"?: {project_ref, logs?, every_seconds?, backfill_hours?} | null}
 *                                        → 201 {client_id, created: true, key, key_hint} for a new client
 *                                        → 200 {client_id, created: false, key_hint} when only the mapping changed
 *   POST /admin/clients/{id}/key         a new key; the old one stops working → {client_id, key, key_hint}
 *   POST /admin/clients/{id}/disable     stop accepting its logs (stored logs stay)
 *   POST /admin/clients/{id}/enable      accept them again
 *   GET  /admin/clients/{id}/status      the client, plus lines since this process started:
 *                                        {accepted, accepted_test, rejected, last_accepted_at, last_test_at, last_reject_reason}
 *                                        and, with a Supabase block, supabase.puller {token_set, running, last_success,
 *                                        last_error, lines}
 * </pre>
 */
public final class AdminApi implements AutoCloseable {
    private static final Logger LOG = LoggerFactory.getLogger(AdminApi.class);
    public static final int MIN_TOKEN = 32;

    private final ClientStore store;
    private final IngestService ingest;
    private final byte[] want;
    private volatile java.util.function.Function<String, Map<String, Object>> pullerInfo;
    private Javalin app;

    public AdminApi(ClientStore store, IngestService ingest, String token) {
        if (token == null || token.trim().length() < MIN_TOKEN) {
            throw new IllegalArgumentException("NIGRANI_ADMIN_TOKEN must be at least " + MIN_TOKEN + " characters");
        }
        this.store = store;
        this.ingest = ingest;
        this.want = ("Bearer " + token.trim()).getBytes(StandardCharsets.UTF_8);
    }

    /** Where status finds a client's Supabase puller facts (Pullers::info), when pullers run in this process. */
    public AdminApi pullers(java.util.function.Function<String, Map<String, Object>> info) {
        this.pullerInfo = info;
        return this;
    }

    public AdminApi start(String host, int port) {
        app = Javalin.create(c -> {
            c.showJavalinBanner = false;
            // Ordinary threads, not virtual ones: Jetty's selector loops block in native code and pin their
            // carrier thread, so with the receiver's server also on virtual threads every carrier can end up
            // pinned (4 + 4 on an 8-core machine) and this port would accept connections but never answer.
            // The admin API gets a handful of calls a day; a small ordinary pool is plenty.
            c.useVirtualThreads = false;
            c.jetty.threadPool = new org.eclipse.jetty.util.thread.QueuedThreadPool(16, 2, 60_000);
            c.http.maxRequestSize = 1024L * 1024;
        });
        app.get("/admin/clients", guard(ctx -> ctx.json(Map.of("clients", store.list()))));
        app.get("/admin/clients/{id}", guard(this::one));
        app.put("/admin/clients/{id}", guard(this::register));
        app.post("/admin/clients/{id}/key", guard(this::newKey));
        app.post("/admin/clients/{id}/disable", guard(ctx -> enable(ctx, false)));
        app.post("/admin/clients/{id}/enable", guard(ctx -> enable(ctx, true)));
        app.get("/admin/clients/{id}/status", guard(this::status));
        app.start(host, port);
        return this;
    }

    /** The port it listens on (for tests that start it on port 0). */
    public int port() {
        return app.port();
    }

    private interface Action {
        void handle(Context ctx) throws Exception;
    }

    /** Check the admin token (in constant time), then run the action; refusals become their status and message. */
    private Handler guard(Action action) {
        return ctx -> {
            ctx.header("Cache-Control", "no-store");
            String auth = ctx.header("Authorization");
            if (auth == null || !MessageDigest.isEqual(want, auth.getBytes(StandardCharsets.UTF_8))) {
                ctx.status(401).json(Map.of("error", "the admin API needs the admin token"));
                return;
            }
            try {
                action.handle(ctx);
            } catch (ClientStore.Refused e) {
                ctx.status(e.status).json(Map.of("error", e.getMessage()));
            } catch (java.io.IOException e) {
                LOG.error("admin {} {} failed: {}", ctx.method(), ctx.path(), e.toString());
                ctx.status(500).json(Map.of("error", "the client list could not be saved; nothing was changed"));
            }
        };
    }

    private void one(Context ctx) throws Exception {
        String id = ctx.pathParam("id");
        var c = store.describe(id);
        if (c.isEmpty()) throw new ClientStore.Refused(404, "no client '" + id + "'");
        ctx.json(c.get());
    }

    private void register(Context ctx) throws Exception {
        JsonNode body;
        try {
            body = Json.MAPPER.readTree(ctx.bodyAsBytes());
        } catch (java.io.IOException e) {
            throw new ClientStore.Refused(400, "body must be JSON: {\"mapping\": {...}, \"rate_limit_per_sec\": n}");
        }
        if (body == null || !body.isObject()) throw new ClientStore.Refused(400, "body must be a JSON object");
        JsonNode rate = body.get("rate_limit_per_sec");
        if (rate != null && !rate.isNull() && !(rate.isIntegralNumber() && rate.canConvertToInt())) throw new ClientStore.Refused(400, "rate_limit_per_sec must be a whole number");
        String id = ctx.pathParam("id");
        ClientStore.Result r = store.register(id, body.get("mapping"), rate == null || rate.isNull() ? null : rate.asInt(), body.get("supabase"));
        LOG.info("admin: client {} {} (key ending {})", id, r.created() ? "added" : "mapping updated", r.keyHint());
        ctx.status(r.created() ? 201 : 200).json(result(r));
    }

    private void newKey(Context ctx) throws Exception {
        ClientStore.Result r = store.newKey(ctx.pathParam("id"));
        LOG.info("admin: client {} has a new key (ending {}); the old key no longer works", r.clientId(), r.keyHint());
        ctx.json(result(r));
    }

    private void enable(Context ctx, boolean on) throws Exception {
        String id = ctx.pathParam("id");
        store.setEnabled(id, on);
        LOG.info("admin: client {} {}", id, on ? "switched on" : "switched off");
        ctx.json(Map.of("client_id", id, "enabled", on));
    }

    private void status(Context ctx) throws Exception {
        String id = ctx.pathParam("id");
        var c = store.describe(id);
        if (c.isEmpty()) throw new ClientStore.Refused(404, "no client '" + id + "'");
        ObjectNode out = c.get();
        IngestService.ClientStats s = ingest == null ? new IngestService.ClientStats(0, 0, 0, null, null, null) : ingest.stats(id);
        out.put("accepted", s.accepted());
        out.put("accepted_test", s.acceptedTest());
        out.put("rejected", s.rejected());
        out.put("last_accepted_at", s.lastAcceptedAt() == null ? null : s.lastAcceptedAt().toString());
        out.put("last_test_at", s.lastTestAt() == null ? null : s.lastTestAt().toString());
        out.put("last_reject_reason", s.lastRejectReason());
        var info = pullerInfo;
        if (out.hasNonNull("supabase") && info != null) ((ObjectNode) out.get("supabase")).set("puller", Json.MAPPER.valueToTree(info.apply(id)));
        ctx.json(out);
    }

    private static Map<String, Object> result(ClientStore.Result r) {
        Map<String, Object> m = new LinkedHashMap<>();
        m.put("client_id", r.clientId());
        m.put("created", r.created());
        if (r.key() != null) m.put("key", r.key());
        m.put("key_hint", r.keyHint());
        return m;
    }

    @Override
    public void close() {
        if (app != null) app.stop();
    }
}
