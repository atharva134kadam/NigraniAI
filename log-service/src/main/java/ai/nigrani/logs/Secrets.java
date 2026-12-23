package ai.nigrani.logs;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;

/**
 * Tokens kept as files in a secrets folder: one file per token, named like its environment variable
 * (NIGRANI_SUPABASE_TOKEN_SHOPSMART), holding only the token. The server admin puts them there; nothing in the
 * dashboard or the admin API writes or returns them. Lets a new client's token be added without restarting.
 */
final class Secrets {
    private static final Logger LOG = LoggerFactory.getLogger(Secrets.class);
    private static final String NAME = "[A-Z_][A-Z0-9_]{0,99}";

    /** The token in {@code dir/name}, trimmed, or "" when there is none. */
    static String read(Path dir, String name) {
        if (name == null || !name.matches(NAME)) return "";
        Path f = dir.resolve(name);
        if (!Files.isRegularFile(f)) return "";
        try {
            String v = Files.readString(f, StandardCharsets.UTF_8).trim();
            return v.length() > 4096 ? "" : v;
        } catch (IOException e) {
            LOG.warn("secrets: {} could not be read: {}", f, e.getMessage());
            return "";
        }
    }

    private Secrets() {}
}
