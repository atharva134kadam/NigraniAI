package ai.nigrani.logs;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CopyOnWriteArrayList;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertTrue;

/** L2: hand edits of clients.json apply while running, and Supabase pullers follow the list. */
class LiveClientListTest {

    private static String entry(String id, String hash, String extra) {
        return "{\"client_id\":\"" + id + "\",\"key_sha256\":\"" + hash + "\"" + extra + "}";
    }

    private static void write(Path f, String... entries) throws Exception {
        Files.writeString(f, "{\"clients\":[" + String.join(",", entries) + "]}");
    }

    private static String supabase(String ref, int every) {
        return ",\"supabase\":{\"project_ref\":\"" + ref + "\",\"token_env\":\"TOKEN_A\",\"every_seconds\":" + every + "}";
    }

    @Test
    void aHandEditAppliesWithoutARestart(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        String[] a = ClientRegistry.newKey(), b = ClientRegistry.newKey();
        write(f, entry("a", a[1], ""));
        ClientStore store = ClientStore.open(f, false);
        List<ClientRegistry> told = new CopyOnWriteArrayList<>();
        store.onChange(told::add);
        assertFalse(store.reloadIfChanged(), "nothing changed yet");

        write(f, entry("a", a[1], ""), entry("b", b[1], ""));
        assertTrue(store.reloadIfChanged());
        assertTrue(store.registry().authenticate(b[0]).isPresent(), "the new client works at once");
        assertEquals(1, told.size());

        write(f, entry("a", a[1], ",\"enabled\":false"), entry("b", b[1], ""));
        assertTrue(store.reloadIfChanged());
        assertFalse(store.registry().authenticate(a[0]).isPresent(), "switched off by hand");
    }

    @Test
    void aBrokenHandEditKeepsTheRunningList(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        String[] a = ClientRegistry.newKey();
        write(f, entry("a", a[1], ""));
        ClientStore store = ClientStore.open(f, false);
        Files.writeString(f, "{\"clients\":[{\"client_id\":\"a\",");          // half-saved
        assertFalse(store.reloadIfChanged());
        Files.writeString(f, "{\"clients\":[]}");                              // empty, and no admin API
        assertFalse(store.reloadIfChanged());
        assertTrue(store.registry().authenticate(a[0]).isPresent(), "still running on the old list");
        write(f, entry("a", a[1], ",\"rate_limit_per_sec\":5"));
        assertTrue(store.reloadIfChanged(), "a good edit after a bad one is picked up");
    }

    @Test
    void aMappingFileEditIsPickedUp(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        Files.createDirectories(dir.resolve("mappings"));
        Files.writeString(dir.resolve("mappings/a.json"), "{\"config_version\":1,\"fields\":{\"msg\":\"message\"}}");
        String[] a = ClientRegistry.newKey();
        write(f, entry("a", a[1], ",\"mapping_file\":\"mappings/a.json\""));
        ClientStore store = ClientStore.open(f, false);
        Files.writeString(dir.resolve("mappings/a.json"), "{\"config_version\":1,\"fields\":{\"text\":\"message\"}}");
        assertTrue(store.reloadIfChanged());
        var mapped = store.registry().find("a").orElseThrow().mapper.map(Json.MAPPER.readTree("{\"text\":\"hello\"}"));
        assertEquals("hello", mapped.get("message").asText());
    }

    @Test
    void changesThroughTheAdminApiAreNotLoadedTwice(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        AtomicInteger told = new AtomicInteger();
        store.onChange(r -> told.incrementAndGet());
        store.register("c1", ClientStoreTest.mapping(), null);
        assertEquals(1, told.get());
        assertFalse(store.reloadIfChanged(), "its own write is already live");
        assertEquals(1, told.get());
    }

    @Test
    void theWatcherFindsEditsOnItsOwn(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        String[] a = ClientRegistry.newKey(), b = ClientRegistry.newKey();
        write(f, entry("a", a[1], ""));
        ClientStore store = ClientStore.open(f, false);
        CountDownLatch seen = new CountDownLatch(1);
        store.onChange(r -> seen.countDown());
        try (AutoCloseable w = store.watch(Duration.ofMillis(50))) {
            write(f, entry("a", a[1], ""), entry("b", b[1], ""));
            assertTrue(seen.await(5, TimeUnit.SECONDS));
        }
        assertTrue(store.registry().authenticate(b[0]).isPresent());
    }

    /** A puller that runs until stopped, counting starts. */
    private static final class FakeJob implements Pullers.Job {
        final CountDownLatch stopped = new CountDownLatch(1);

        @Override
        public void run() {
            try {
                stopped.await();
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }

        @Override
        public void stop() {
            stopped.countDown();
        }
    }

    @Test
    void pullersFollowTheList(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        String h = "ab".repeat(32), h2 = "cd".repeat(32);
        List<String> started = new CopyOnWriteArrayList<>();
        Pullers pullers = new Pullers((id, s, token) -> {
            started.add(id + ":" + s.everySeconds() + ":" + token);
            return new FakeJob();
        }, Map.of("TOKEN_A", "sbp_secret")::get, 5_000);

        write(f, entry("a", h, supabase("projectaaaaaaaaaaaaa", 60)), entry("b", h2, ""));
        ClientStore store = ClientStore.open(f, false);
        store.onChange(pullers);
        pullers.accept(store.registry());
        assertEquals(java.util.Set.of("a"), pullers.clients(), "only clients with a supabase block");
        assertEquals(Boolean.TRUE, pullers.info("a").get("running"));
        assertFalse(pullers.info("a").toString().contains("sbp_secret"), "never the token");

        write(f, entry("a", h, supabase("projectaaaaaaaaaaaaa", 120)), entry("b", h2, ""));
        store.reloadIfChanged();
        assertEquals(List.of("a:60:sbp_secret", "a:120:sbp_secret"), started, "settings changed: a fresh puller");

        write(f, entry("a", h, supabase("projectaaaaaaaaaaaaa", 120) + ",\"enabled\":false"), entry("b", h2, ""));
        store.reloadIfChanged();
        assertEquals(0, pullers.count(), "switched off: stopped");

        write(f, entry("a", h, supabase("projectaaaaaaaaaaaaa", 120)), entry("b", h2, supabase("projectbbbbbbbbbbbbb", 60)));
        store.reloadIfChanged();
        assertEquals(java.util.Set.of("a", "b"), pullers.clients());
        pullers.close();
        assertEquals(0, pullers.count());
    }

    @Test
    void noTokenNoPullerAndABadStartIsSkipped(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        write(f, entry("a", "ab".repeat(32), supabase("projectaaaaaaaaaaaaa", 60)));
        ClientRegistry reg = ClientRegistry.load(f);
        Pullers none = new Pullers((id, s, t) -> new FakeJob(), name -> null, 1000);
        none.accept(reg);
        assertEquals(0, none.count(), "token not set");
        assertEquals(Boolean.FALSE, none.info("a").get("token_set"));
        assertEquals(Boolean.FALSE, none.info("a").get("running"));
        Pullers failing = new Pullers((id, s, t) -> {
            throw new java.io.IOException("state dir not writable");
        }, name -> "sbp_x", 1000);
        failing.accept(reg);
        assertEquals(0, failing.count(), "a puller that can't start is skipped, not fatal");
    }
}
