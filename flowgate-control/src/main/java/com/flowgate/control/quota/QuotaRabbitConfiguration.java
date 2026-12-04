package com.flowgate.control.quota;

import org.springframework.amqp.core.*;
import org.springframework.amqp.rabbit.config.SimpleRabbitListenerContainerFactory;
import org.springframework.amqp.rabbit.connection.CachingConnectionFactory;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;

@Configuration
@ConditionalOnProperty(name={"FLOWGATE_V12_ASYNC_ENABLED","FLOWGATE_V13_SETTLEMENT_ENABLED"}, havingValue="true")
public class QuotaRabbitConfiguration {
    static final String EXCHANGE = "flowgate.quota.v13.exchange";
    static final String ROUTE = "quota.v13.settlement";
    static final String MAIN = "flowgate.quota.v13.main";
    static final String RETRY = "flowgate.quota.v13.retry";
    static final String POISON = "flowgate.quota.v13.poison";

    @Bean
    Declarables quotaV13Topology() {
        // 与既有 V12 业务共用传输连接；消息只路由到第五链的持久队列。
        var main = QueueBuilder.durable(MAIN).quorum().withArgument("x-dead-letter-strategy","at-least-once")
                .withArgument("x-overflow","reject-publish").deadLetterExchange(EXCHANGE).deadLetterRoutingKey("poison").build();
        var retry = QueueBuilder.durable(RETRY).quorum().withArgument("x-dead-letter-strategy","at-least-once")
                .withArgument("x-overflow","reject-publish").ttl(5000).deadLetterExchange(EXCHANGE).deadLetterRoutingKey(ROUTE).build();
        return new Declarables(new DirectExchange(EXCHANGE,true,false), main, retry, QueueBuilder.durable(POISON).quorum().build(),
                new Binding(MAIN,Binding.DestinationType.QUEUE,EXCHANGE,ROUTE,null),
                new Binding(RETRY,Binding.DestinationType.QUEUE,EXCHANGE,"retry",null),
                new Binding(POISON,Binding.DestinationType.QUEUE,EXCHANGE,"poison",null));
    }

    @Bean
    SimpleRabbitListenerContainerFactory quotaV13RabbitFactory(
            @Qualifier("apiUsageConnectionFactory") CachingConnectionFactory connection) {
        var factory = new SimpleRabbitListenerContainerFactory();
        factory.setConnectionFactory(connection);
        factory.setAcknowledgeMode(AcknowledgeMode.MANUAL);
        factory.setConcurrentConsumers(4);
        factory.setPrefetchCount(32);
        factory.setRecoveryInterval(5000L);
        factory.setDefaultRequeueRejected(true);
        factory.setMissingQueuesFatal(false);
        return factory;
    }
}
