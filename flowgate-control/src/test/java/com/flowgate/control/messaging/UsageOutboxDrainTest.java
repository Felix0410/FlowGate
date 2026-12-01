package com.flowgate.control.messaging;

import java.util.concurrent.atomic.AtomicInteger;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class UsageOutboxDrainTest {
    @Test
    void stopsOnPartialOrUnconfirmedBatch() {
        var batches = new AtomicInteger();
        UsageOutboxDrain.run(() -> batches.incrementAndGet() == 1);
        assertEquals(2, batches.get());
    }

    @Test
    void boundsContinuousBacklogPerTick() {
        var batches = new AtomicInteger();
        UsageOutboxDrain.run(() -> {
            batches.incrementAndGet();
            return true;
        });
        assertTrue(batches.get() > 1 && batches.get() <= 16);
    }
}
