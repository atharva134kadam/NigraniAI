package ai.nigrani.logs;

import java.io.IOException;
import java.util.List;

/**
 * Where the writer puts finished rows. ClickHouseSink and FileSink. Each row says its table: activity_logs, or
 * database_logs for database activity (contract C9).
 * A sink must be durable when write() returns (the writer then commits the Kafka offsets) and must skip
 * rows whose id it already holds, so a replay after a crash never creates duplicates.
 */
public interface Sink extends AutoCloseable {

    /** One finished row: the client it belongs to, its id, the row as JSON text, and its table. */
    record Row(String clientId, String id, String json, String table) {
        public Row(String clientId, String id, String json) {
            this(clientId, id, json, IngestService.ACTIVITY);
        }

        public boolean database() {
            return IngestService.DATABASE.equals(table);
        }
    }

    /** Store the rows durably; returns how many were new (the rest were already stored). */
    int write(List<Row> rows) throws IOException;

    @Override
    void close() throws IOException;
}
