package com.flowgate.gateway.quota;

import io.lettuce.core.ClientOptions;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.api.StatefulRedisConnection;
import io.lettuce.core.codec.StringCodec;
import jakarta.annotation.PreDestroy;
import java.util.concurrent.atomic.AtomicReference;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;

/** 专用计量连接。后台经数据库认可后建立；请求线程只能借用一条已验证连接。 */
@Component
final class QuotaRedisConnection {
    record Approval(long generation, String runId) {
        Approval {
            if (generation <= 0 || runId == null || !runId.matches("[0-9a-f]{40}")) {
                throw new IllegalArgumentException("无效的计量恢复证明");
            }
        }
    }

    record Verified(Approval approval, StatefulRedisConnection<String, String> connection) {}

    private final AtomicReference<Verified> active = new AtomicReference<>();
    private final RedisClient client = RedisClient.create();

    QuotaRedisConnection() {
        // 1. 物理连接断开后不能重连或暂存命令，包括同一 chargeId 的请求重试。
        client.setOptions(ClientOptions.builder()
                .autoReconnect(false)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS)
                .requestQueueSize(1024)
                .build());
    }

    Mono<Verified> verify(RedisURI uri, Approval approval) {
        return Mono.defer(() -> {
            // 2. 每次用新对象建立连接，同一物理连接核对服务端身份后才允许原子替换。
            return Mono.fromFuture(client.connectAsync(StringCodec.UTF8, uri).toCompletableFuture())
                    .flatMap(connection -> connection.reactive().info("server")
                            .filter(info -> info.lines().anyMatch(("run_id:" + approval.runId())::equals))
                            .switchIfEmpty(Mono.error(new IllegalStateException("Redis 实例未经认可")))
                            .map(info -> new Verified(approval, connection))
                            .doOnError(error -> connection.closeAsync())
                            .doOnCancel(connection::closeAsync));
        });
    }

    boolean install(Verified expected, Verified candidate) {
        // 3. 异步验证期间的更高版本或撤销不能被迟到的连接覆盖。
        if (!candidate.connection().isOpen() || !active.compareAndSet(expected, candidate)) {
            candidate.connection().closeAsync();
            return false;
        }
        if (expected != null) expected.connection().closeAsync();
        return true;
    }

    Verified current() {
        Verified verified = active.get();
        return verified != null && verified.connection().isOpen() ? verified : null;
    }

    @PreDestroy
    void close() {
        Verified verified = active.getAndSet(null);
        if (verified != null) verified.connection().close();
        client.shutdown();
    }
}
