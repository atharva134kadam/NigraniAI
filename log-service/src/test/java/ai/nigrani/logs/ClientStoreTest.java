package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ClientStoreTest {

    static JsonNode mapping() throws Exception {
        return Json.MAPPER.readTree(Files.readString(Path.of("config/mappings/shopsmart.json")));
    }

    @Test
    void aNewClientGetsAKeyThatWorksAtOnce(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        assertTrue(store.registry().all().isEmpty(), "starts with no clients and no file");
        ClientStore.Result r = store.register("hotel-one", mapping(), null);
        assertTrue(r.created());
        assertTrue(r.key().startsWith("nlk_"));
        assertEquals(r.key().substring(r.key().length() - 4), r.keyHint());
        assertEquals("hotel-one", store.registry().authenticate(r.key()).orElseThrow().id, "no restart needed");
        String saved = Files.readString(dir.resolve("clients.json"));
        assertFalse(saved.contains(r.key()), "only the key's hash is saved");
        assertTrue(Files.exists(dir.resolve("mappings/hotel-one.json")));
        assertEquals(ClientStore.DEFAULT_RATE, store.describe("hotel-one").orElseThrow().get("rate_limit_per_sec").asInt());
    }

    @Test
    void changingTheMappingKeepsTheKey(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        String key = store.register("c1", mapping(), 50).key();
        var m = (com.fasterxml.jackson.databind.node.ObjectNode) mapping();
        m.put("timezone", "Asia/Kolkata");
        ClientStore.Result again = store.register("c1", m, null);
        assertFalse(again.created());
        assertNull(again.key(), "the key is never shown again");
        assertTrue(store.registry().authenticate(key).isPresent());
        assertEquals(50, store.describe("c1").orElseThrow().get("rate_limit_per_sec").asInt(), "rate kept");
        assertTrue(Files.readString(dir.resolve("mappings/c1.json")).contains("Asia/Kolkata"));
    }

    @Test
    void aNewKeyReplacesTheOldOne(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        String old = store.register("c1", mapping(), null).key();
        String fresh = store.newKey("c1").key();
        assertFalse(store.registry().authenticate(old).isPresent());
        assertTrue(store.registry().authenticate(fresh).isPresent());
        assertThrows(ClientStore.Refused.class, () -> store.newKey("nobody"));
    }

    @Test
    void switchingOffRefusesTheKeyAndKeepsTheClient(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        String key = store.register("c1", mapping(), null).key();
        store.setEnabled("c1", false);
        assertFalse(store.registry().authenticate(key).isPresent());
        assertFalse(store.describe("c1").orElseThrow().get("enabled").asBoolean());
        store.setEnabled("c1", true);
        assertTrue(store.registry().authenticate(key).isPresent());
    }

    @Test
    void badInputChangesNothing(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        store.register("c1", mapping(), null);
        String before = Files.readString(dir.resolve("clients.json"));
        var bad = (com.fasterxml.jackson.databind.node.ObjectNode) mapping();
        ((com.fasterxml.jackson.databind.node.ObjectNode) bad.get("fields")).put("x", "not_a_field");
        ClientStore.Refused e = assertThrows(ClientStore.Refused.class, () -> store.register("c2", bad, null));
        assertTrue(e.getMessage().contains("not_a_field"));
        assertThrows(ClientStore.Refused.class, () -> store.register("Bad Name", mapping(), null));
        assertThrows(ClientStore.Refused.class, () -> store.register("../etc", mapping(), null));
        assertThrows(ClientStore.Refused.class, () -> store.register("c3", mapping(), 0));
        assertThrows(ClientStore.Refused.class, () -> store.register("c3", Json.MAPPER.readTree("[1]"), null));
        assertEquals(before, Files.readString(dir.resolve("clients.json")));
        assertFalse(Files.exists(dir.resolve("mappings/c2.json")));
        assertEquals(1, store.registry().all().size());
    }

    @Test
    void keepsWhatItDoesNotKnow(@TempDir Path dir) throws Exception {
        String[] k = ClientRegistry.newKey();
        Files.createDirectories(dir.resolve("mappings"));
        Files.copy(Path.of("config/mappings/shopsmart.json"), dir.resolve("mappings/shopsmart.json"));
        Files.writeString(dir.resolve("clients.json"), "{\"_about\":\"hand-made\",\"clients\":[{\"client_id\":\"shopsmart\",\"key_sha256\":\"" + k[1]
                + "\",\"mapping_file\":\"mappings/shopsmart.json\",\"supabase\":{\"project_ref\":\"abcdefghijklmnopqrst\",\"token_env\":\"NIGRANI_SUPABASE_TOKEN_SHOPSMART\"}}]}");
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        store.register("other", mapping(), null);
        String saved = Files.readString(dir.resolve("clients.json"));
        assertTrue(saved.contains("hand-made") && saved.contains("NIGRANI_SUPABASE_TOKEN_SHOPSMART"));
        assertTrue(store.registry().authenticate(k[0]).isPresent(), "the hand-made client still works");
        assertNull(store.describe("shopsmart").orElseThrow().get("key_hint").textValue());
        assertEquals("abcdefghijklmnopqrst", store.describe("shopsmart").orElseThrow().get("supabase").get("project_ref").asText());
        assertFalse(store.describe("shopsmart").orElseThrow().toString().contains(k[1]), "the hash is never shown");
    }

    @Test
    void aBrokenFileOnDiskIsPutBack(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        String key = store.register("c1", mapping(), null).key();
        // someone breaks c1's mapping file by hand; the next change can't be read back, so nothing changes
        Files.writeString(dir.resolve("mappings/c1.json"), "{\"config_version\": 2}");
        assertThrows(java.io.IOException.class, () -> store.register("c2", mapping(), null));
        assertFalse(Files.readString(dir.resolve("clients.json")).contains("\"c2\""));
        assertFalse(Files.exists(dir.resolve("mappings/c2.json")));
        assertTrue(store.registry().authenticate(key).isPresent(), "the running list is unchanged");
        assertNotNull(store.describe("c1").orElse(null));
    }

    @Test
    void supabaseSettingsAreSetKeptAndRemoved(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        var sb = Json.MAPPER.readTree("{\"project_ref\":\"abcdefghijklmnopqrst\",\"logs\":[\"auth\",\"api\"],\"every_seconds\":30,\"extra\":\"dropped\"}");
        store.register("shop-one", mapping(), null, sb);
        var c = store.registry().find("shop-one").orElseThrow();
        assertEquals("NIGRANI_SUPABASE_TOKEN_SHOP_ONE", c.supabase.tokenEnv(), "the token variable is named after the client");
        assertEquals(30, c.supabase.everySeconds());
        JsonNode shown = store.describe("shop-one").orElseThrow().get("supabase");
        assertEquals("[\"auth\",\"api\"]", shown.get("logs").toString());
        assertFalse(Files.readString(dir.resolve("clients.json")).contains("dropped"), "only the fields the puller reads are kept");

        store.register("shop-one", mapping(), null, null);
        assertNotNull(store.registry().find("shop-one").orElseThrow().supabase, "left out: kept");
        store.register("shop-one", mapping(), null, com.fasterxml.jackson.databind.node.NullNode.getInstance());
        assertNull(store.registry().find("shop-one").orElseThrow().supabase, "null: removed");
        assertTrue(store.describe("shop-one").orElseThrow().get("supabase").isNull());
    }

    @Test
    void badSupabaseSettingsAreRefusedAndChangeNothing(@TempDir Path dir) throws Exception {
        ClientStore store = ClientStore.open(dir.resolve("clients.json"));
        store.register("c1", mapping(), null);
        String before = Files.readString(dir.resolve("clients.json"));
        for (String bad : new String[]{"{\"project_ref\":\"Not-A-Ref\"}", "{\"project_ref\":\"abcdefghijklmnopqrst\",\"logs\":[\"storage\"]}",
                "{\"project_ref\":\"abcdefghijklmnopqrst\",\"every_seconds\":5}", "{\"project_ref\":\"abcdefghijklmnopqrst\",\"logs\":\"api\"}", "\"abc\""}) {
            ClientStore.Refused e = assertThrows(ClientStore.Refused.class, () -> store.register("c1", mapping(), null, Json.MAPPER.readTree(bad)), bad);
            assertEquals(400, e.status);
        }
        assertEquals(before, Files.readString(dir.resolve("clients.json")));
    }

    @Test
    void tokensCanComeFromTheSecretsFolder(@TempDir Path dir) throws Exception {
        assertEquals("", Secrets.read(dir, "NIGRANI_SUPABASE_TOKEN_C1"), "no file: no token");
        Files.writeString(dir.resolve("NIGRANI_SUPABASE_TOKEN_C1"), "  sbp_test_token\n");
        assertEquals("sbp_test_token", Secrets.read(dir, "NIGRANI_SUPABASE_TOKEN_C1"));
        assertEquals("", Secrets.read(dir, "../NIGRANI_SUPABASE_TOKEN_C1"), "only plain variable names");
        assertEquals("", Secrets.read(dir, "lower"));
    }
}
