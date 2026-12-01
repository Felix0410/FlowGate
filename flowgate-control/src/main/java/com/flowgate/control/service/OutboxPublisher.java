package com.flowgate.control.service;
import com.flowgate.control.async.*;

import com.flowgate.control.messaging.RabbitDelivery;
import com.flowgate.control.messaging.UsageOutboxDrain;
import java.util.concurrent.atomic.AtomicBoolean;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;

/** 短事务租约后持久确认；维护切换必须先退出全部Control并等待租约耗尽。 */
@Component
@ConditionalOnProperty(prefix="flowgate.async",name="enabled",havingValue="true")
public class OutboxPublisher {
    private final OutboxClaimService claims;private final RabbitTemplate rabbit;private final LegacyTransportFence fence;private final AsyncDiagnostics diagnostics;
    private final AtomicBoolean busy=new AtomicBoolean();
    public OutboxPublisher(OutboxClaimService claims,@Qualifier("legacyUsageRabbitTemplate")RabbitTemplate rabbit,LegacyTransportFence fence,AsyncDiagnostics diagnostics){this.claims=claims;this.rabbit=rabbit;this.fence=fence;this.diagnostics=diagnostics;}
    @Scheduled(fixedDelayString="${flowgate.async.poll-ms:1000}") public void publish(){
        if(!fence.allows("RABBIT")||!busy.compareAndSet(false,true))return;
        try{
            // 1. 每批仍最多两条，满批且逐条确认后才在本轮预算内领取后续批次。
            UsageOutboxDrain.run(this::publishBatch);
            diagnostics.publisherTick(true);
        }catch(RuntimeException unavailable){diagnostics.publisherTick(false);diagnostics.count("workerUnavailable");}
        // 调度入口异常时仍释放本机执行标记。
        finally{busy.set(false);}
    }

    private boolean publishBatch() {
        if (!fence.allows("RABBIT")) return false;
        var rows = claims.claim(2);
        boolean confirmed = true;
        for (var row : rows) {
            if (!fence.allows("RABBIT") || Thread.currentThread().isInterrupted()) return false;
            try {
                // 2. 领取事务已提交，逐条校验原 eventId，并等待持久 Confirm 与 mandatory return。
                var event = UsageGrantedEvent.parse(row.payloadJson);
                if (!event.eventId().equals(row.eventId)) throw new IllegalArgumentException("INVALID_EVENT");
                RabbitDelivery.confirmed(rabbit, LegacyUsageRabbitConfiguration.EXCHANGE, "granted", event.canonical(), event.eventId(), 0);
                boolean written = claims.sent(row) == 1;
                diagnostics.count(written ? "sent" : "staleOwner");
                confirmed &= written;
            } catch (IllegalArgumentException invalid) {
                claims.failed(row, "INVALID_EVENT");
                confirmed = false;
            } catch (Exception unavailable) {
                claims.failed(row, "BROKER_UNAVAILABLE");
                diagnostics.count("sendFailed");
                confirmed = false;
                if (unavailable instanceof InterruptedException) Thread.currentThread().interrupt();
            }
        }
        // 3. 部分失败保留原租约/退避语义，并停止本轮继续领取。
        return confirmed && rows.size() == 2;
    }
}
