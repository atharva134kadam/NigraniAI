package ai.nigrani.logs;

import com.fasterxml.jackson.databind.JsonNode;

import java.io.BufferedReader;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashMap;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.stream.Stream;

/**
 * Writes rows as NDJSON, one file per client per day: {outDir}/{client}/activity-YYYY-MM-DD.ndjson (UTC), and
 * database activity (contract C9) in {outDir}/{client}/database-YYYY-MM-DD.ndjson.
 * Each batch is flushed to disk (fsync) before write() returns. Ids already written are remembered (the
 * last 200,000 per client, seeded from the two newest files at start), so a batch replayed after a crash
 * is not written twice. A line cut off by a crash is closed off and left for the reader to skip.
 */
public final class FileSink implements Sink {

    static final int REMEMBER_IDS = 200_000;

    private final Path outDir;
    private final Map<String, LinkedHashSet<String>> seen = new HashMap<>();
    private final Map<Path, FileChannel> open = new HashMap<>();

    public FileSink(Path outDir) throws IOException {
        this.outDir = outDir;
        Files.createDirectories(outDir);
    }

    @Override
    public synchronized int write(List<Row> rows) throws IOException {
        Map<Path, StringBuilder> byFile = new LinkedHashMap<>();
        List<Row> fresh = new ArrayList<>();
        java.util.Set<String> inBatch = new java.util.HashSet<>();
        for (Row r : rows) {
            if (idsOf(r.clientId()).contains(r.id()) || !inBatch.add(r.clientId() + "/" + r.id())) continue;
            byFile.computeIfAbsent(fileFor(r.clientId(), LocalDate.now(ZoneOffset.UTC), r.database()), k -> new StringBuilder())
                    .append(r.json()).append('\n');
            fresh.add(r);
        }
        for (Map.Entry<Path, StringBuilder> e : byFile.entrySet()) {
            FileChannel ch = channel(e.getKey());
            ByteBuffer buf = ByteBuffer.wrap(e.getValue().toString().getBytes(StandardCharsets.UTF_8));
            while (buf.hasRemaining()) ch.write(buf);
            ch.force(false);
        }
        // Remember ids only once they are safely on disk: a failed write is retried in full.
        for (Row r : fresh) {
            LinkedHashSet<String> ids = idsOf(r.clientId());
            ids.add(r.id());
            if (ids.size() > REMEMBER_IDS) {
                var it = ids.iterator();
                it.next();
                it.remove();
            }
        }
        return fresh.size();
    }

    Path fileFor(String client, LocalDate day) {
        return fileFor(client, day, false);
    }

    Path fileFor(String client, LocalDate day, boolean database) {
        return outDir.resolve(client).resolve((database ? "database-" : "activity-") + day + ".ndjson");
    }

    private FileChannel channel(Path file) throws IOException {
        FileChannel ch = open.get(file);
        if (ch != null) return ch;
        Files.createDirectories(file.getParent());
        boolean cutOff = false;                               // a line cut short by a crash is closed off
        if (Files.exists(file) && Files.size(file) > 0) {
            try (FileChannel r = FileChannel.open(file, StandardOpenOption.READ)) {
                ByteBuffer last = ByteBuffer.allocate(1);
                r.read(last, r.size() - 1);
                cutOff = last.get(0) != '\n';
            }
        }
        ch = FileChannel.open(file, StandardOpenOption.CREATE, StandardOpenOption.WRITE, StandardOpenOption.APPEND);
        if (cutOff) ch.write(ByteBuffer.wrap(new byte[]{'\n'}));
        // Keep at most a few files open; days roll over and old handles are closed.
        if (open.size() >= 16) {
            for (FileChannel c : open.values()) c.close();
            open.clear();
        }
        open.put(file, ch);
        return ch;
    }

    private LinkedHashSet<String> idsOf(String client) throws IOException {
        LinkedHashSet<String> ids = seen.get(client);
        if (ids != null) return ids;
        ids = new LinkedHashSet<>();
        Path dir = outDir.resolve(client);
        if (Files.isDirectory(dir)) {
            List<Path> files;
            try (Stream<Path> s = Files.list(dir)) {
                files = new ArrayList<>(s.filter(p -> p.getFileName().toString().matches("(activity|database)-\\d{4}-\\d{2}-\\d{2}\\.ndjson"))
                        .sorted(Comparator.comparing((Path p) -> p.getFileName().toString().substring(p.getFileName().toString().indexOf('-') + 1))
                                .reversed()).limit(4).toList());
            }
            java.util.Collections.reverse(files);
            for (Path f : files) {
                try (BufferedReader in = Files.newBufferedReader(f, StandardCharsets.UTF_8)) {
                    String line;
                    while ((line = in.readLine()) != null) {
                        String id = idOf(line);
                        if (id != null) ids.add(id);
                    }
                }
            }
            while (ids.size() > REMEMBER_IDS) {
                var it = ids.iterator();
                it.next();
                it.remove();
            }
        }
        seen.put(client, ids);
        return ids;
    }

    static String idOf(String line) {
        if (line.isBlank()) return null;
        try {
            JsonNode n = Json.MAPPER.readTree(line);
            return n.hasNonNull("id") ? n.get("id").asText() : null;
        } catch (IOException e) {
            return null;                                      // a line cut off by a crash
        }
    }

    @Override
    public synchronized void close() throws IOException {
        for (FileChannel c : open.values()) c.close();
        open.clear();
    }
}
