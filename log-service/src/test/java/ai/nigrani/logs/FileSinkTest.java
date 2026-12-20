package ai.nigrani.logs;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardOpenOption;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.List;

import static org.junit.jupiter.api.Assertions.assertEquals;

class FileSinkTest {

    private static Sink.Row row(String id) {
        return new Sink.Row("shopsmart", id, "{\"id\":\"" + id + "\",\"message\":\"m\"}");
    }

    private static List<String> lines(Path out) throws Exception {
        Path f = out.resolve("shopsmart").resolve("activity-" + LocalDate.now(ZoneOffset.UTC) + ".ndjson");
        return Files.readAllLines(f, StandardCharsets.UTF_8).stream().filter(l -> !l.isBlank()).toList();
    }

    @Test
    void writesEachIdOnce(@TempDir Path out) throws Exception {
        try (FileSink s = new FileSink(out)) {
            assertEquals(2, s.write(List.of(row("a"), row("b"))));
            assertEquals(1, s.write(List.of(row("b"), row("c"), row("c"))));
        }
        assertEquals(3, lines(out).size());
    }

    @Test
    void remembersIdsAfterARestart(@TempDir Path out) throws Exception {
        try (FileSink s = new FileSink(out)) {
            s.write(List.of(row("a"), row("b")));
        }
        try (FileSink s = new FileSink(out)) {          // a replay after a crash
            assertEquals(1, s.write(List.of(row("a"), row("b"), row("c"))));
        }
        assertEquals(List.of("a", "b", "c"), lines(out).stream().map(FileSink::idOf).toList());
    }

    @Test
    void closesOffALineCutByACrash(@TempDir Path out) throws Exception {
        try (FileSink s = new FileSink(out)) {
            s.write(List.of(row("a")));
        }
        Path f = out.resolve("shopsmart").resolve("activity-" + LocalDate.now(ZoneOffset.UTC) + ".ndjson");
        Files.writeString(f, "{\"id\":\"half", StandardOpenOption.APPEND);
        try (FileSink s = new FileSink(out)) {
            s.write(List.of(row("b")));
        }
        List<String> ls = lines(out);
        assertEquals(3, ls.size());
        assertEquals("b", FileSink.idOf(ls.get(2)), "the new row starts on its own line");
    }

    @Test
    void databaseRowsGoToTheirOwnFile(@TempDir Path out) throws Exception {
        try (FileSink s = new FileSink(out)) {
            assertEquals(2, s.write(List.of(row("a"), new Sink.Row("shopsmart", "d1", "{\"id\":\"d1\"}", "database_logs"))));
        }
        assertEquals(1, lines(out).size());
        Path db = out.resolve("shopsmart").resolve("database-" + LocalDate.now(ZoneOffset.UTC) + ".ndjson");
        assertEquals(List.of("{\"id\":\"d1\"}"), Files.readAllLines(db, StandardCharsets.UTF_8));
        try (FileSink again = new FileSink(out)) {
            assertEquals(0, again.write(List.of(new Sink.Row("shopsmart", "d1", "{\"id\":\"d1\"}", "database_logs"))), "remembered after a restart");
        }
    }
}
