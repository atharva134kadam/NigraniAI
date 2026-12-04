package ai.nigrani.logs;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;

class ClientRegistryTest {

    @Test
    void acceptsOnlyTheRightKey(@TempDir Path dir) throws Exception {
        String[] k = ClientRegistry.newKey();
        Files.writeString(dir.resolve("clients.json"),
                "{\"clients\":[{\"client_id\":\"shopsmart\",\"key_sha256\":\"" + k[1] + "\",\"rate_limit_per_sec\":10}]}");
        ClientRegistry reg = ClientRegistry.load(dir.resolve("clients.json"));
        assertEquals("shopsmart", reg.authenticate(k[0]).orElseThrow().id);
        assertFalse(reg.authenticate(k[0] + "x").isPresent());
        assertFalse(reg.authenticate("").isPresent());
        assertFalse(reg.authenticate(null).isPresent());
        assertFalse(Files.readString(dir.resolve("clients.json")).contains(k[0]), "only the hash is stored");
    }

    @Test
    void rateLimitAllowsABurstThenStops(@TempDir Path dir) throws Exception {
        String[] k = ClientRegistry.newKey();
        Files.writeString(dir.resolve("clients.json"),
                "{\"clients\":[{\"client_id\":\"c1\",\"key_sha256\":\"" + k[1] + "\",\"rate_limit_per_sec\":10}]}");
        ClientRegistry.Client c = ClientRegistry.load(dir.resolve("clients.json")).authenticate(k[0]).orElseThrow();
        assertTrue(c.tryAcquire(20));      // 2 seconds' worth
        assertFalse(c.tryAcquire(20));
    }

    @Test
    void refusesBrokenFiles(@TempDir Path dir) throws Exception {
        Path f = dir.resolve("clients.json");
        assertThrows(IOException.class, () -> ClientRegistry.load(f));
        Files.writeString(f, "{\"clients\":[{\"client_id\":\"Bad Name\",\"key_sha256\":\"00\"}]}");
        assertThrows(IOException.class, () -> ClientRegistry.load(f));
        Files.writeString(f, "{\"clients\":[]}");
        assertThrows(IOException.class, () -> ClientRegistry.load(f));
    }
}
