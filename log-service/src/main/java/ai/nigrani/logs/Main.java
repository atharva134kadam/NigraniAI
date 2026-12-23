package ai.nigrani.logs;

import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.common.serialization.StringDeserializer;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.Properties;

/**
 * java -jar target/log-service.jar &lt;command&gt;
 * <pre>
 *   all                   receiver + writer (+ Supabase pullers) in one process (simplest on a laptop)
 *   receiver              only the HTTP front door (POST /ingest, GET /health)
 *   writer                only Kafka → local files
 *   puller                only the Supabase log pullers (clients with a "supabase" block in clients.json)
 * </pre>
 * clients.json and the mapping files are followed while running: hand edits apply within seconds (ClientStore),
 * and Supabase pullers start and stop with them (Pullers).
 * <pre>
 *   keygen &lt;client_id&gt;    print a new API key and the line for config/clients.json
 *   check &lt;mapping&gt; &lt;file&gt;  try a client's mapping on a log file (no Kafka needed): what passes, what is rejected, what is masked
 *   archive [--dry-run] [--client ID]   move logs older than NIGRANI_HOT_DAYS from ClickHouse to archive files now
 * </pre>
 * The writer (all, writer) also runs the archive once a day when the sink is ClickHouse (NIGRANI_ARCHIVE=off stops it).
 */
public final class Main {
    private static final Logger LOG = LoggerFactory.getLogger(Main.class);

    public static void main(String[] args) throws Exception {
        String cmd = args.length > 0 ? args[0] : "all";
        Config cfg = Config.fromEnv();
        if (!cmd.equals("keygen") && !cmd.equals("check")) KafkaSecurity.checkProduction(cfg);
        switch (cmd) {
            case "keygen" -> keygen(args.length > 1 ? args[1] : "shopsmart");
            case "check" -> {
                if (args.length < 3) {
                    System.err.println("usage: java -jar target/log-service.jar check <mapping.json> <logs.ndjson>");
                    System.exit(2);
                }
                System.exit(Check.run(java.nio.file.Path.of(args[1]), java.nio.file.Path.of(args[2])));
            }
            case "archive" -> System.exit(archiveNow(cfg, args));
            case "receiver" -> runReceiver(cfg, clientStore(cfg));
            case "writer" -> runWriter(cfg, true);
            case "puller" -> {
                if (runPullers(cfg, clientStore(cfg)).count() == 0) {
                    LOG.warn("no client in {} has a \"supabase\" block with its token set yet; waiting for one to be added", cfg.clientsFile());
                }
                new java.util.concurrent.CountDownLatch(1).await();    // keep running: clients can be added later
            }
            case "all" -> {
                Writer w = runWriter(cfg, false);
                ClientStore store = clientStore(cfg);
                AdminApi admin = runReceiver(cfg, store);
                Pullers pullers = runPullers(cfg, store);
                if (admin != null) admin.pullers(pullers::info);
                LOG.info("writer running alongside the receiver");
                Runtime.getRuntime().addShutdownHook(new Thread(w::stop));
            }
            default -> {
                System.err.println("usage: java -jar target/log-service.jar [all|receiver|writer|puller|keygen <client_id>|check <mapping> <file>|archive [--dry-run] [--client ID]]");
                System.exit(2);
            }
        }
    }

    private static Archiver archiver(Config cfg) throws Exception {
        ClickHouseSink ch = new ClickHouseSink(cfg.clickhouseUrl(), cfg.clickhouseUser(), cfg.clickhousePassword(),
                cfg.outDir().resolveSibling("dead-letter")).ensureSchema();
        S3Copy s3 = S3Copy.fromEnv(System.getenv());
        if (s3 != null) LOG.info("archive: files are also copied to {}", s3.where());
        return new Archiver(ch, cfg.archiveDir(), cfg.hotDays(), cfg.archiveKeepDays(), java.time.Clock.systemUTC()).withS3(s3);
    }

    private static int archiveNow(Config cfg, String[] args) throws Exception {
        boolean dry = false;
        String client = null;
        for (int i = 1; i < args.length; i++) {
            if (args[i].equals("--dry-run")) dry = true;
            else if (args[i].equals("--client") && i + 1 < args.length) client = args[++i];
            else {
                System.err.println("usage: java -jar target/log-service.jar archive [--dry-run] [--client ID]");
                return 2;
            }
        }
        Archiver.Result r = archiver(cfg).run(client, dry);
        if (dry) {
            System.out.println(r.days().isEmpty()
                    ? "nothing older than " + cfg.hotDays() + " days in ClickHouse"
                    : r.days().size() + " client-days older than " + cfg.hotDays() + " days would be archived:");
            r.days().forEach(d -> System.out.println("  " + d));
        } else {
            System.out.println("archived " + r.rows() + " rows into " + r.files() + " files; finished " + r.resumed()
                    + " interrupted; removed " + r.pruned() + " files older than " + cfg.archiveKeepDays() + " days → " + cfg.archiveDir().toAbsolutePath());
            if (r.copied() + r.copyPending() > 0) {
                System.out.println("copied " + r.copied() + " files to S3" + (r.copyPending() > 0 ? "; " + r.copyPending() + " failed and will be retried" : ""));
            }
        }
        return 0;
    }

    /** The daily archive, in the writer process: first a minute after start, then every 24 hours. */
    private static void scheduleArchive(Config cfg) throws Exception {
        Archiver a = archiver(cfg);
        Metrics.read("nigrani_archive_s3_pending_files", a::copyPending);
        var timer = java.util.concurrent.Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "archiver");
            t.setDaemon(true);
            return t;
        });
        timer.scheduleWithFixedDelay(() -> {
            try {
                a.run(null, false);
            } catch (Exception e) {
                LOG.error("archive failed (nothing was deleted that isn't in a verified file); retrying in 24 h: {}", e.toString());
            }
        }, 1, 24 * 60, java.util.concurrent.TimeUnit.MINUTES);
        LOG.info("archive: daily, logs older than {} days → {} (kept {} days)", cfg.hotDays(), cfg.archiveDir().toAbsolutePath(), cfg.archiveKeepDays());
    }

    private static void keygen(String clientId) {
        String[] k = ClientRegistry.newKey();
        System.out.println("API key for " + clientId + " (shown once; give it to the client, keep it out of git):");
        System.out.println("  " + k[0]);
        System.out.println();
        System.out.println("Add this to config/clients.json:");
        System.out.println("  { \"client_id\": \"" + clientId + "\", \"key_sha256\": \"" + k[1] + "\", \"rate_limit_per_sec\": 2000, \"mapping_file\": \"mappings/" + clientId + ".json\" }");
    }

    /**
     * The receiver. With NIGRANI_ADMIN_TOKEN set, the admin API starts too (AdminApi, on NIGRANI_ADMIN_HOST:
     * NIGRANI_ADMIN_PORT, default 127.0.0.1:8096) and clients can be added while running, so the service may
     * start with no clients yet.
     */
    private static AdminApi runReceiver(Config cfg, ClientStore store) throws Exception {
        String adminToken = env("NIGRANI_ADMIN_TOKEN", "");
        Topics.ensure(cfg);
        Receiver r = new Receiver(cfg, store::registry).start();
        AdminApi admin = null;
        if (!adminToken.isEmpty()) {
            String host = env("NIGRANI_ADMIN_HOST", "127.0.0.1");
            int port = Integer.parseInt(env("NIGRANI_ADMIN_PORT", "8096"));
            admin = new AdminApi(store, r.ingestService(), adminToken).start(host, port);
            Runtime.getRuntime().addShutdownHook(new Thread(admin::close));
            LOG.info("admin API on http://{}:{}/admin/clients ({} clients now)", host, port, store.registry().all().size());
        }
        Runtime.getRuntime().addShutdownHook(new Thread(r::close));
        LOG.info("receiver listening on http://localhost:{}  (POST /ingest, GET /health) → Kafka {} topic {}", cfg.port(), cfg.kafka(), cfg.topic());
        return admin;
    }

    /**
     * The process's client list. It follows hand edits of clients.json and its mapping files every
     * NIGRANI_CLIENTS_CHECK_SECONDS (default 5; 0 turns it off). With the admin API on, it may start empty.
     */
    private static ClientStore clientStore(Config cfg) throws Exception {
        ClientStore store = ClientStore.open(cfg.clientsFile(), !env("NIGRANI_ADMIN_TOKEN", "").isEmpty());
        int every = Integer.parseInt(env("NIGRANI_CLIENTS_CHECK_SECONDS", "5"));
        if (every > 0) {
            AutoCloseable w = store.watch(java.time.Duration.ofSeconds(every));
            Runtime.getRuntime().addShutdownHook(new Thread(() -> {
                try {
                    w.close();
                } catch (Exception ignored) {
                    // shutting down
                }
            }));
            LOG.info("following changes to {} every {} s", cfg.clientsFile(), every);
        }
        return store;
    }

    /**
     * One Supabase log puller per switched-on client with a "supabase" block, on its own thread, following the
     * client list as it changes (Pullers). Its token comes from the environment variable the block names or, when
     * that is empty, from a file of the same name in the secrets folder (NIGRANI_SECRETS_DIR, default the
     * "secrets" folder next to clients.json), so a token can be added without a restart: the list is checked
     * again every 30 s. A client without a token is skipped with a warning. NIGRANI_SUPABASE_API (default
     * https://api.supabase.com) and NIGRANI_STATE_DIR (default data/state).
     */
    private static Pullers runPullers(Config cfg, ClientStore store) {
        String apiBase = env("NIGRANI_SUPABASE_API", "https://api.supabase.com");
        java.nio.file.Path stateDir = java.nio.file.Path.of(env("NIGRANI_STATE_DIR", "data/state"));
        IngestService[] ingest = {null};
        Pullers pullers = new Pullers((id, settings, token) -> {
            if (ingest[0] == null) {
                Topics.ensure(cfg);
                ingest[0] = new IngestService(Receiver.producer(cfg.kafka()), cfg.topic());
            }
            SupabasePuller p = new SupabasePuller(id, settings, token, new SupabaseLogs(apiBase), ingest[0], stateDir, java.time.Clock.systemUTC());
            Metrics.read("nigrani_supabase_lines_total", p::queuedTotal, "client", id);
            Metrics.read("nigrani_supabase_last_success_seconds", () -> p.lastSuccess() == null ? Double.NaN
                    : (System.currentTimeMillis() - p.lastSuccess().toEpochMilli()) / 1000.0, "client", id);
            return new Pullers.Job() {
                @Override
                public void run() {
                    p.run();
                }

                @Override
                public void stop() {
                    p.stop();
                }

                @Override
                public java.time.Instant lastSuccess() {
                    return p.lastSuccess();
                }

                @Override
                public String lastError() {
                    return p.lastError();
                }

                @Override
                public long lines() {
                    return p.queuedTotal();
                }
            };
        }, tokens(cfg));
        store.onChange(pullers);
        pullers.accept(store.registry());
        var recheck = java.util.concurrent.Executors.newSingleThreadScheduledExecutor(r -> {
            Thread t = new Thread(r, "pullers-recheck");
            t.setDaemon(true);
            return t;
        });
        recheck.scheduleWithFixedDelay(() -> {
            try {
                pullers.accept(store.registry());
            } catch (RuntimeException e) {
                LOG.warn("checking the Supabase pullers failed: {}", e.toString());
            }
        }, 30, 30, java.util.concurrent.TimeUnit.SECONDS);
        Runtime.getRuntime().addShutdownHook(new Thread(() -> {
            recheck.shutdownNow();
            pullers.close();
        }));
        return pullers;
    }

    /** Where a Supabase token is looked up: the environment first, then the secrets folder. */
    static java.util.function.Function<String, String> tokens(Config cfg) {
        java.nio.file.Path dir = java.nio.file.Path.of(env("NIGRANI_SECRETS_DIR",
                cfg.clientsFile().toAbsolutePath().getParent().resolve("secrets").toString()));
        return name -> {
            String v = env(name, "");
            return v.isEmpty() ? Secrets.read(dir, name) : v;
        };
    }

    private static String env(String name, String fallback) {
        String v = System.getenv(name);
        return v == null || v.isBlank() ? fallback : v.trim();
    }

    private static Writer runWriter(Config cfg, boolean block) throws Exception {
        Topics.ensure(cfg);
        Properties p = new Properties();
        p.put(ConsumerConfig.BOOTSTRAP_SERVERS_CONFIG, cfg.kafka());
        p.put(ConsumerConfig.GROUP_ID_CONFIG, "nigrani-writer");
        p.put(ConsumerConfig.ENABLE_AUTO_COMMIT_CONFIG, false);        // committed only after the sink stored the batch
        p.put(ConsumerConfig.AUTO_OFFSET_RESET_CONFIG, "earliest");
        p.put(ConsumerConfig.MAX_POLL_RECORDS_CONFIG, Writer.BATCH_ROWS);
        // A writer that crashed is noticed after 10 s (default 45 s), so a restarted one takes over quickly.
        p.put(ConsumerConfig.SESSION_TIMEOUT_MS_CONFIG, 10_000);
        p.put(ConsumerConfig.HEARTBEAT_INTERVAL_MS_CONFIG, 3_000);
        p.put(ConsumerConfig.KEY_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class.getName());
        p.put(ConsumerConfig.VALUE_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class.getName());
        Sink sink = cfg.sink().equals("file")
                ? new FileSink(cfg.outDir())
                : new ClickHouseSink(cfg.clickhouseUrl(), cfg.clickhouseUser(), cfg.clickhousePassword(),
                        cfg.outDir().resolveSibling("dead-letter")).ensureSchema();
        Writer w = new Writer(new KafkaConsumer<>(KafkaSecurity.apply(p)), cfg.topic(), sink);
        Metrics.read("nigrani_rows_written_total", w::written);
        Metrics.read("nigrani_rows_skipped_total", w::skipped);
        Metrics.read("nigrani_write_failures_total", w::failures);
        Metrics.read("nigrani_writer_lag_rows", w::lag);
        if (cfg.sink().equals("clickhouse") && cfg.archiveDaily()) scheduleArchive(cfg);
        Thread t = new Thread(() -> {
            try {
                w.run();
            } finally {
                try {
                    sink.close();
                } catch (Exception ignored) {
                    // closing on shutdown
                }
            }
        }, "writer");
        LOG.info("writer reading {} → {}", cfg.topic(), cfg.sink().equals("file") ? cfg.outDir().toAbsolutePath() : cfg.clickhouseUrl() + " " + ClickHouseSink.TABLE);
        if (block) {
            Runtime.getRuntime().addShutdownHook(new Thread(() -> {
                w.stop();
                try {
                    t.join(10_000);
                } catch (InterruptedException ignored) {
                    Thread.currentThread().interrupt();
                }
            }));
            t.start();
            t.join();
        } else {
            t.start();
        }
        return w;
    }

    private Main() {}
}
