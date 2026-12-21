package ai.nigrani.logs;

import org.apache.kafka.clients.admin.Admin;
import org.apache.kafka.clients.admin.AdminClientConfig;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.common.errors.TopicExistsException;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.TimeUnit;

/** Creates the log topic on first start, with a size and age limit so Kafka can never fill the disk. */
public final class Topics {
    private static final Logger LOG = LoggerFactory.getLogger(Topics.class);

    public static final long RETENTION_MS = 7L * 24 * 3600 * 1000;           // 7 days
    public static final long RETENTION_BYTES_TOTAL = 1024L * 1024 * 1024;   // 1 GB across all partitions

    public static Admin admin(String bootstrap) {
        Properties p = new Properties();
        p.put(AdminClientConfig.BOOTSTRAP_SERVERS_CONFIG, bootstrap);
        p.put(AdminClientConfig.REQUEST_TIMEOUT_MS_CONFIG, 5000);
        p.put(AdminClientConfig.DEFAULT_API_TIMEOUT_MS_CONFIG, 8000);
        return Admin.create(KafkaSecurity.apply(p));
    }

    /** Wait (up to 2 minutes) for Kafka to be reachable, then create the topic if it is missing. */
    public static void ensure(Config cfg) throws InterruptedException {
        long until = System.currentTimeMillis() + 120_000;
        try (Admin admin = admin(cfg.kafka())) {
            while (true) {
                try {
                    NewTopic t = new NewTopic(cfg.topic(), cfg.partitions(), (short) 1).configs(Map.of(
                            "retention.ms", Long.toString(RETENTION_MS),
                            "retention.bytes", Long.toString(RETENTION_BYTES_TOTAL / cfg.partitions()),
                            "cleanup.policy", "delete"));
                    admin.createTopics(List.of(t)).all().get(10, TimeUnit.SECONDS);
                    LOG.info("created topic {} ({} partitions, 7 days / 1 GB)", cfg.topic(), cfg.partitions());
                    return;
                } catch (ExecutionException e) {
                    if (e.getCause() instanceof TopicExistsException) return;
                    if (System.currentTimeMillis() > until) throw new IllegalStateException("Kafka at " + cfg.kafka() + " is not reachable: " + e.getCause());
                    LOG.info("waiting for Kafka at {} …", cfg.kafka());
                    Thread.sleep(3000);
                } catch (java.util.concurrent.TimeoutException e) {
                    if (System.currentTimeMillis() > until) throw new IllegalStateException("Kafka at " + cfg.kafka() + " is not reachable (is Docker Desktop running?)");
                    LOG.info("waiting for Kafka at {} …", cfg.kafka());
                }
            }
        }
    }

    private Topics() {}
}
