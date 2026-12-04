package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.node.ObjectNode;

import java.io.BufferedReader;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Instant;
import java.util.Map;
import java.util.TreeMap;

/**
 * Dry run of a client's mapping on a log file: every line goes through map → validate → mask exactly as
 * POST /ingest does, but nothing is sent anywhere. Used when onboarding a client to get the mapping right.
 */
final class Check {

    static int run(Path mapping, Path file) throws IOException {
        LogMapper mapper = LogMapper.load(mapping);
        Instant now = Instant.now();
        long lines = 0, ok = 0, masked = 0;
        Map<String, Integer> reasons = new TreeMap<>();
        Map<String, Integer> kinds = new TreeMap<>();
        ObjectNode example = null;
        try (BufferedReader in = Files.newBufferedReader(file, StandardCharsets.UTF_8)) {
            String line;
            while ((line = in.readLine()) != null) {
                if (line.isBlank()) continue;
                lines++;
                try {
                    JsonNode n = Json.MAPPER.readTree(line);
                    ObjectNode row = LogValidator.finish(mapper.map(n), now);
                    ok++;
                    if (row.get("pii_masked").asBoolean()) {
                        masked++;
                        row.get("masked_pii_types").forEach(k -> kinds.merge(k.asText(), 1, Integer::sum));
                    }
                    if (example == null) example = row;
                } catch (IOException e) {
                    reasons.merge("not valid JSON", 1, Integer::sum);
                } catch (LogMapper.MappingException | LogValidator.Rejected e) {
                    reasons.merge(e.getMessage(), 1, Integer::sum);
                }
            }
        }
        System.out.printf("%d lines: %d would be accepted, %d rejected; %d with personal data masked %s%n",
                lines, ok, lines - ok, masked, kinds.isEmpty() ? "" : kinds);
        reasons.forEach((r, n) -> System.out.printf("  %6d  %s%n", n, r));
        if (example != null) {
            System.out.println("first accepted line, as it would be stored:");
            System.out.println(Json.MAPPER.writerWithDefaultPrettyPrinter().writeValueAsString(example));
        }
        return lines > 0 && ok == lines ? 0 : 1;
    }

    private Check() {}
}
