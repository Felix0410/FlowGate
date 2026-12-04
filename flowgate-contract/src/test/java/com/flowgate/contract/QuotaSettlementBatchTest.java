package com.flowgate.contract;

import java.time.Instant;
import java.util.List;
import java.util.UUID;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class QuotaSettlementBatchTest {
    private QuotaGrantEvent event(long seq) {
        long now = Instant.parse("2026-12-01T01:23:45.123Z").toEpochMilli();
        return new QuotaGrantEvent(UUID.randomUUID().toString(),1,2,3,seq,4,5,6,7,
                "metered",8,9,"a".repeat(64),"202612",2,100,now,now-100,10);
    }

    @Test
    void preservesCanonicalEventAcrossRedisAndRabbitSerializations() {
        var first = event(1);
        var second = event(2);
        assertEquals(first,QuotaGrantEvent.fromRedis(first.canonical()));
        var batch = QuotaSettlementBatch.of(List.of(first,second));
        assertEquals(batch,QuotaSettlementBatch.parse(SnapshotCodec.JSON.writeValueAsString(batch)));
    }

    @Test
    void rejectsMissingSequencesAndConflictingHashes() {
        assertThrows(IllegalArgumentException.class,() -> QuotaSettlementBatch.of(List.of(event(1),event(3))));
        assertThrows(IllegalArgumentException.class,() -> new QuotaSettlementBatch(1,2,1,1,
                List.of(new QuotaSettlementBatch.Entry(event(1),"a".repeat(64)))));
    }
}
