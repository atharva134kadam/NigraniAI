package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import org.apache.kafka.clients.producer.MockProducer;
import org.apache.kafka.common.serialization.StringSerializer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class AdminApiTest {

    private static final String TOKEN = "test-admin-token-0123456789-abcdefghij";
    private final HttpClient http = HttpClient.newHttpClient();
    private ClientStore store;
    private IngestService ingest;
    private AdminApi api;
    @TempDir
    Path dir;

    @BeforeEach
    void start() throws Exception {
        store = ClientStore.open(dir.resolve("clients.json"));
        ingest = new IngestService(new MockProducer<>(true, new StringSerializer(), new StringSerializer()), "t");
        api = new AdminApi(store, ingest, TOKEN).start("127.0.0.1", 0);
    }

    @AfterEach
    void stop() {
        api.close();
    }

    private HttpResponse<String> call(String method, String path, String body, String token) throws Exception {
        HttpRequest.Builder b = HttpRequest.newBuilder(URI.create("http://127.0.0.1:" + api.port() + path))
                .method(method, body == null ? HttpRequest.BodyPublishers.noBody() : HttpRequest.BodyPublishers.ofString(body));
        if (token != null) b.header("Authorization", "Bearer " + token);
        return http.send(b.build(), HttpResponse.BodyHandlers.ofString(StandardCharsets.UTF_8));
    }

    private HttpResponse<String> call(String method, String path, String body) throws Exception {
        return call(method, path, body, TOKEN);
    }

    private static JsonNode json(HttpResponse<String> r) throws Exception {
        return Json.MAPPER.readTree(r.body());
    }

    private static String registerBody() throws Exception {
        return "{\"mapping\":" + ClientStoreTest.mapping() + ",\"rate_limit_per_sec\":500}";
    }

    @Test
    void everyCallNeedsTheToken() throws Exception {
        assertEquals(401, call("GET", "/admin/clients", null, null).statusCode());
        assertEquals(401, call("GET", "/admin/clients", null, TOKEN + "x").statusCode());
        assertEquals(401, call("PUT", "/admin/clients/c1", registerBody(), "wrong").statusCode());
        assertTrue(store.registry().all().isEmpty(), "nothing was added");
        assertEquals(200, call("GET", "/admin/clients", null).statusCode());
    }

    @Test
    void refusesAShortToken() {
        assertThrows(IllegalArgumentException.class, () -> new AdminApi(store, ingest, "short"));
        assertThrows(IllegalArgumentException.class, () -> new AdminApi(store, ingest, null));
    }

    @Test
    void registerShowsTheKeyOnceThenStatusCountsLines() throws Exception {
        HttpResponse<String> r = call("PUT", "/admin/clients/hotel-one", registerBody());
        assertEquals(201, r.statusCode());
        assertEquals("no-store", r.headers().firstValue("Cache-Control").orElse(""));
        String key = json(r).get("key").asText();
        assertTrue(key.startsWith("nlk_"));

        HttpResponse<String> again = call("PUT", "/admin/clients/hotel-one", registerBody());
        assertEquals(200, again.statusCode());
        assertFalse(json(again).has("key"), "the key is not shown a second time");

        HttpResponse<String> list = call("GET", "/admin/clients", null);
        assertFalse(list.body().contains(key) || list.body().contains("key_sha256"), "no key or hash in the list");
        assertEquals(500, json(list).get("clients").get(0).get("rate_limit_per_sec").asInt());

        var client = store.registry().authenticate(key).orElseThrow();
        String line = "{\"@timestamp\":\"2026-12-03T09:00:00Z\",\"log.level\":\"info\",\"service.name\":\"api\",\"event.category\":\"request\",\"message\":\"hi\"}";
        ingest.ingest(client, line.getBytes(StandardCharsets.UTF_8), null, "test");
        ingest.ingest(client, (line + "\n" + line).getBytes(StandardCharsets.UTF_8), null);
        JsonNode st = json(call("GET", "/admin/clients/hotel-one/status", null));
        assertEquals(2, st.get("accepted").asInt());
        assertEquals(1, st.get("accepted_test").asInt());
        assertTrue(st.get("last_accepted_at").isTextual());
        assertEquals(key.substring(key.length() - 4), st.get("key_hint").asText());
    }

    @Test
    void newKeyDisableAndEnable() throws Exception {
        String old = json(call("PUT", "/admin/clients/c1", registerBody())).get("key").asText();
        HttpResponse<String> nk = call("POST", "/admin/clients/c1/key", null);
        assertEquals(200, nk.statusCode());
        String fresh = json(nk).get("key").asText();
        assertFalse(store.registry().authenticate(old).isPresent());
        assertTrue(store.registry().authenticate(fresh).isPresent());

        assertEquals(200, call("POST", "/admin/clients/c1/disable", null).statusCode());
        assertFalse(store.registry().authenticate(fresh).isPresent());
        assertFalse(json(call("GET", "/admin/clients/c1", null)).get("enabled").asBoolean());
        assertEquals(200, call("POST", "/admin/clients/c1/enable", null).statusCode());
        assertTrue(store.registry().authenticate(fresh).isPresent());
    }

    @Test
    void refusalsSayWhy() throws Exception {
        assertEquals(404, call("GET", "/admin/clients/nobody", null).statusCode());
        assertEquals(404, call("POST", "/admin/clients/nobody/key", null).statusCode());
        assertEquals(404, call("GET", "/admin/clients/nobody/status", null).statusCode());
        assertEquals(400, call("PUT", "/admin/clients/c1", "not json").statusCode());
        assertEquals(400, call("PUT", "/admin/clients/c1", "{\"rate_limit_per_sec\":5}").statusCode(), "no mapping");
        assertEquals(400, call("PUT", "/admin/clients/c1", "{\"mapping\":" + ClientStoreTest.mapping() + ",\"rate_limit_per_sec\":1.5}").statusCode());
        HttpResponse<String> bad = call("PUT", "/admin/clients/c1", "{\"mapping\":{\"config_version\":1,\"fields\":{\"a\":\"nope\"}}}");
        assertEquals(400, bad.statusCode());
        assertTrue(json(bad).get("error").asText().contains("nope"));
        assertEquals(400, call("PUT", "/admin/clients/Bad_Name", registerBody()).statusCode());
        assertFalse(Files.exists(dir.resolve("clients.json")), "nothing was written");
    }

    @Test
    void supabaseSettingsGoInAndStatusShowsThePuller() throws Exception {
        api.pullers(id -> java.util.Map.of("token_set", false, "running", false));
        String body = "{\"mapping\":" + ClientStoreTest.mapping() + ",\"supabase\":{\"project_ref\":\"abcdefghijklmnopqrst\",\"logs\":[\"auth\"]}}";
        assertEquals(201, call("PUT", "/admin/clients/c1", body).statusCode());
        JsonNode st = json(call("GET", "/admin/clients/c1/status", null));
        assertEquals("NIGRANI_SUPABASE_TOKEN_C1", st.get("supabase").get("token_env").asText());
        assertFalse(st.get("supabase").get("puller").get("token_set").asBoolean());
        HttpResponse<String> bad = call("PUT", "/admin/clients/c1", "{\"mapping\":" + ClientStoreTest.mapping() + ",\"supabase\":{\"project_ref\":\"x\"}}");
        assertEquals(400, bad.statusCode());
        assertTrue(json(bad).get("error").asText().startsWith("supabase:"));
        assertEquals(200, call("PUT", "/admin/clients/c1", "{\"mapping\":" + ClientStoreTest.mapping() + ",\"supabase\":null}").statusCode());
        assertTrue(json(call("GET", "/admin/clients/c1/status", null)).get("supabase").isNull());
    }
}
