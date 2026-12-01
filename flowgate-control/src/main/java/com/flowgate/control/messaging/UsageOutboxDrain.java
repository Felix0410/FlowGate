package com.flowgate.control.messaging;

import java.time.Duration;
import java.util.function.BooleanSupplier;

/** 一轮有限追赶，用于有连续积压的用量队列，空闲仍按原轮询周期。 */
public final class UsageOutboxDrain {
    private static final int MAX_BATCHES = 16;
    private static final long BUDGET_NANOS = Duration.ofMillis(200).toNanos();

    private UsageOutboxDrain() {}

    public static void run(BooleanSupplier fullBatchConfirmed) {
        long started = System.nanoTime();
        for (int batch = 0; batch < MAX_BATCHES; batch++) {
            // 只有完整批次成功才追赶。超出时间预算后不再领取下一批。
            if (!fullBatchConfirmed.getAsBoolean() || System.nanoTime() - started >= BUDGET_NANOS) {
                return;
            }
        }
    }
}
