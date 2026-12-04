package com.flowgate.contract;

import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.List;

public record QuotaSettlementBatch(long reservationId, long epoch, long firstSeq, long lastSeq, List<Entry> events) {
    public static final int MAX_EVENTS = 100;
    public static final int MAX_BYTES = 256 * 1024;

    public record Entry(QuotaGrantEvent event, String eventHash) {}

    public QuotaSettlementBatch {
        if (events == null || events.isEmpty() || events.size() > MAX_EVENTS || firstSeq <= 0
                || lastSeq < firstSeq || lastSeq - firstSeq != events.size() - 1) throw invalid();
        var chargeIds = new HashSet<String>();
        long seq = firstSeq;
        for (Entry item : events) {
            if (item == null || item.event() == null) throw invalid();
            var event = item.event();
            if (event.reservationId() != reservationId || event.epoch() != epoch || event.eventSeq() != seq++
                    || !event.eventHash().equals(item.eventHash()) || !chargeIds.add(event.chargeId())) throw invalid();
        }
        events = List.copyOf(events);
    }

    public static QuotaSettlementBatch of(List<QuotaGrantEvent> events) {
        var first = events.get(0);
        var last = events.get(events.size() - 1);
        return new QuotaSettlementBatch(first.reservationId(),first.epoch(),first.eventSeq(),last.eventSeq(),
                events.stream().map(event -> new Entry(event,event.eventHash())).toList());
    }

    public static QuotaSettlementBatch parse(String json) {
        if (json.getBytes(StandardCharsets.UTF_8).length > MAX_BYTES) throw invalid();
        try {
            return SnapshotCodec.JSON.readValue(json,QuotaSettlementBatch.class);
        } catch (RuntimeException malformed) {
            throw invalid();
        }
    }

    private static IllegalArgumentException invalid() {
        return new IllegalArgumentException("V13 消息批次错误、存在间断或摘要不一致");
    }
}
