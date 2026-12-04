package com.flowgate.gateway.quota;

import com.flowgate.contract.QuotaRuntimeApproval;
import io.lettuce.core.RedisURI;
import io.micrometer.core.instrument.MeterRegistry;
import jakarta.annotation.PreDestroy;
import java.time.Duration;
import java.util.concurrent.atomic.AtomicBoolean;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import org.springframework.web.reactive.function.client.WebClient;
import reactor.core.Disposable;
import reactor.core.publisher.Mono;

@Component
@ConditionalOnProperty(name="FLOWGATE_V13_RUNTIME_ENABLED", havingValue="true")
final class QuotaRuntimePolling {
    private final WebClient control;
    private final RedisURI redisUri;
    private final QuotaRedisConnection connections;
    private final AtomicBoolean busy = new AtomicBoolean();
    private long approvedVersion = -1;
    private QuotaRuntimeApproval lastApproval;
    private volatile Disposable poll;

    QuotaRuntimePolling(QuotaRedisConnection connections, MeterRegistry metrics,
            @Value("${flowgate.control-uri}") String controlUri,
            @Value("${flowgate.internal-key}") String internalKey,
            @Value("${FG_REDIS_HOST:127.0.0.1}") String host,
            @Value("${FG_REDIS_PORT:6379}") int port,
            @Value("${FG_REDIS_PASSWORD:}") String password,
            @Value("${FG_REDIS_DATABASE:0}") int database) {
        this.connections = connections;
        metrics.gauge("flowgate.quota.runtime.ready",connections,source -> source.current() == null ? 0 : 1);
        this.control = WebClient.builder().baseUrl(controlUri).defaultHeader("X-FlowGate-Internal-Key",internalKey)
                .codecs(config -> config.defaultCodecs().maxInMemorySize(4096)).build();
        var uri = RedisURI.Builder.redis(host,port).withDatabase(database).withTimeout(Duration.ofSeconds(2));
        if (!password.isEmpty()) uri.withPassword(password.toCharArray());
        this.redisUri = uri.build();
    }

    @Scheduled(fixedDelayString="${flowgate.quota.v13.runtime-poll-ms:1000}")
    void poll() {
        if (!busy.compareAndSet(false,true)) return;
        // 1. 后台读取 Control/MySQL 裁决。计量请求不触发本轮询；网络短断依靠现有投影租约失效。
        poll = control.get().uri("/internal/quota/v13/runtime").retrieve().bodyToMono(QuotaRuntimeApproval.class)
                .timeout(Duration.ofSeconds(2)).flatMap(this::apply)
                .doFinally(signal -> busy.set(false))
                .subscribe(ignored -> {}, error -> {});
    }

    private Mono<Void> apply(QuotaRuntimeApproval approved) {
        // 2. 更低版本或相同版本内容冲突均关闭门禁；不把到达顺序当作版本。
        if (approved.version() < approvedVersion || (approved.version() == approvedVersion && !approved.equals(lastApproval))) {
            connections.revoke();
            return Mono.empty();
        }
        approvedVersion = approved.version();
        lastApproval = approved;
        if (!approved.ready()) {
            connections.revoke();
            return Mono.empty();
        }

        // 3. 现有连接仅在与 DB 裁决一致时复用。断链后的新连接必须独立校验 run_id 和持久化配置。
        var proof = new QuotaRedisConnection.Approval(approved.generation(),approved.runId());
        var current = connections.current();
        if (current != null && current.approval().equals(proof)) return Mono.empty();
        connections.revoke();
        return connections.verify(redisUri,proof).doOnNext(candidate -> connections.install(null,candidate)).then();
    }

    @PreDestroy
    void shutdown() {
        var current = poll;
        if (current != null) current.dispose();
    }
}
