package com.flowgate.control.portal;

import com.flowgate.control.messaging.RabbitDelivery;
import com.flowgate.control.messaging.UsageOutboxDrain;
import com.rabbitmq.client.Channel;
import java.util.concurrent.atomic.AtomicBoolean;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;
import org.springframework.scheduling.annotation.Scheduled;

/** Outbox 租约和持久 Confirm。消费事务提交后手动 ACK，至少一次投递。 */
@Component
@ConditionalOnProperty(name="FLOWGATE_V12_ASYNC_ENABLED", havingValue="true")
public class ApiUsageWorker {
    private static final org.slf4j.Logger LOG = org.slf4j.LoggerFactory.getLogger(ApiUsageWorker.class);

    private final ApiUsageService usage;
    private final RabbitTemplate rabbit;
    private final AtomicBoolean busy = new AtomicBoolean();

    public ApiUsageWorker(ApiUsageService usage, RabbitTemplate apiUsageRabbitTemplate) {
        this.usage = usage;
        this.rabbit = apiUsageRabbitTemplate;
    }

    @Scheduled(fixedDelay=1000)
    public void publish() {
        if (!busy.compareAndSet(false, true)) return;
        // 1. 空闲时仅查一批。有积压时保留每批两个租约，在有限轮次内逐批确认。
        try {
            UsageOutboxDrain.run(this::publishBatch);
        } catch (RuntimeException unavailable) {
            LOG.warn("V12 RabbitMQ投递暂不可用，保留原事件等待租约重试");
        } finally {
            busy.set(false);
        }
    }

    private boolean publishBatch() {
        var rows = usage.claim(2);
        boolean confirmed = true;
        for (var row : rows) {
            if (Thread.currentThread().isInterrupted()) return false;
            try {
                // 2. 每条只有收到 Broker Confirm 且没有 return 才能写 SENT。
                var event = ApiUsageGrantedEvent.parse(PortalStore.s(row, "payload_json"));
                if (!event.eventId().equals(row.get("event_id"))) throw new IllegalArgumentException();
                RabbitDelivery.confirmed(rabbit, ApiUsageRabbitConfiguration.EXCHANGE, "granted", event.canonical(), event.eventId(), 0);
                confirmed &= usage.sent(row) == 1;
            } catch (IllegalArgumentException permanent) {
                usage.failed(row, "INVALID_OUTBOX_PERMANENT");
                confirmed = false;
            } catch (Exception unavailable) {
                usage.failed(row, "RABBIT_PUBLISH_UNAVAILABLE");
                confirmed = false;
                if (unavailable instanceof InterruptedException) Thread.currentThread().interrupt();
            }
        }
        // 3. 失败、迟到 owner 或不足一批时停止追赶，原有退避和手动 ACK 继续生效。
        return confirmed && rows.size() == 2;
    }

    @RabbitListener(queues=ApiUsageRabbitConfiguration.QUEUE, containerFactory="apiUsageRabbitFactory")
    public void receive(Message message, Channel channel) throws Exception {
        RabbitDelivery.receive(message, channel, rabbit, ApiUsageRabbitConfiguration.EXCHANGE, usage::process);
    }
}
