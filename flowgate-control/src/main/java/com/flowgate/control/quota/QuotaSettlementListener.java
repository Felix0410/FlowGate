package com.flowgate.control.quota;

import com.flowgate.contract.QuotaSettlementBatch;
import com.flowgate.control.messaging.RabbitDelivery;
import com.rabbitmq.client.Channel;
import org.springframework.amqp.core.Message;
import org.springframework.amqp.rabbit.annotation.RabbitListener;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.stereotype.Component;

@Component
@ConditionalOnProperty(name={"FLOWGATE_V12_ASYNC_ENABLED","FLOWGATE_V13_SETTLEMENT_ENABLED"}, havingValue="true")
public class QuotaSettlementListener {
    private final QuotaSettlementService settlement;
    private final RabbitTemplate rabbit;

    public QuotaSettlementListener(QuotaSettlementService settlement,
            @Qualifier("apiUsageRabbitTemplate") RabbitTemplate rabbit) {
        this.settlement = settlement;
        this.rabbit = rabbit;
    }

    @RabbitListener(queues=QuotaRabbitConfiguration.MAIN,containerFactory="quotaV13RabbitFactory")
    public void receive(Message message, Channel channel) throws Exception {
        // 独立事务提交返回后才 ACK；网络丢 ACK 时交给账本唯一键及内容核对。
        RabbitDelivery.receive(message,channel,rabbit,QuotaRabbitConfiguration.EXCHANGE,"retry",
                QuotaSettlementBatch.MAX_BYTES, payload -> settlement.settle(QuotaSettlementBatch.parse(payload)));
    }
}
