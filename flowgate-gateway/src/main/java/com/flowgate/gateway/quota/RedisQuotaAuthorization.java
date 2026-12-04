package com.flowgate.gateway.quota;

import com.flowgate.contract.QuotaCharge;
import com.flowgate.contract.QuotaPolicy;
import io.lettuce.core.KeyValue;
import io.lettuce.core.ScriptOutputType;
import io.lettuce.core.api.reactive.RedisReactiveCommands;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.List;
import org.springframework.stereotype.Component;
import reactor.core.publisher.Mono;
import reactor.util.retry.Retry;

@Component
final class RedisQuotaAuthorization {
    private static final String GRANT = loadScript();
    private static final DateTimeFormatter PERIOD = DateTimeFormatter.ofPattern("uuuuMM").withZone(ZoneOffset.UTC);
    private final QuotaRedisConnection connections;

    RedisQuotaAuthorization(QuotaRedisConnection connections) {
        this.connections = connections;
    }

    Mono<String> authorize(QuotaPolicy.Plan plan, QuotaCharge charge, Instant started) {
        return Mono.defer(() -> {
            var verified = connections.current();
            if (verified == null) return Mono.error(unavailable());
            var redis = verified.connection().reactive();
            String principalKey = "fg:v13:principal:" + charge.principalId();
            // 1. 仅用服务端身份定位池；Lua 在同一连接再次校验全部投影和指针。
            return redis.hget(principalKey, "app").filter(RedisQuotaAuthorization::identifier)
                    .flatMap(app -> locate(redis, plan, charge, started, verified.approval(), principalKey, app))
                    .switchIfEmpty(Mono.error(unavailable()))
                    .timeout(Duration.ofSeconds(2))
                    .onErrorMap(error -> error instanceof QuotaDenied ? error : unavailable());
        });
    }

    private Mono<String> locate(RedisReactiveCommands<String, String> redis, QuotaPolicy.Plan plan,
            QuotaCharge charge, Instant started, QuotaRedisConnection.Approval approval, String principalKey, String app) {
        String appKey = "fg:v13:app:" + app;
        String period = PERIOD.format(started);
        String poolKey = "fg:v13:pool:" + app + ":" + plan.apiId() + ":" + period;
        return Mono.zip(redis.hget(appKey, "developer").filter(RedisQuotaAuthorization::identifier),
                redis.hmget(poolKey, "reservation", "epoch").filter(KeyValue::hasValue).map(KeyValue::getValue)
                        .collectList().filter(values -> values.size() == 2 && values.stream().allMatch(RedisQuotaAuthorization::identifier)))
                .flatMap(pool -> {
                    String developer = pool.getT1();
                    String reservation = pool.getT2().get(0);
                    String epoch = pool.getT2().get(1);
                    String[] keys = {"fg:v13:runtime", principalKey, appKey, "fg:v13:developer:" + developer, poolKey,
                            "fg:v13:quota:" + reservation, "fg:v13:plan:" + plan.appliedVersion() + ":" + plan.policyId() + ":" + plan.routeId()};
                    String[] args = {Long.toString(approval.generation()), approval.runId(), epoch, charge.chargeId(),
                            Long.toString(started.toEpochMilli()), Long.toString(charge.principalId()),
                            Long.toString(charge.credentialGeneration()), app, developer, Long.toString(plan.apiId()), period,
                            plan.routeId(), Long.toString(plan.policyId()), Long.toString(plan.appliedVersion()),
                            plan.snapshotChecksum(), Integer.toString(plan.units()), reservation};
                    // 2. 回执超时只在原物理连接、原池和原授权 ID 上重试一次，重新定位会破坏幂等。
                    return Mono.defer(() -> redis.<List<Object>>eval(GRANT, ScriptOutputType.MULTI, keys, args).single()
                            .timeout(Duration.ofMillis(700)))
                            .retryWhen(Retry.max(1).filter(java.util.concurrent.TimeoutException.class::isInstance))
                            .map(RedisQuotaAuthorization::result);
                });
    }

    private static String result(List<Object> reply) {
        if (reply.isEmpty() || !(reply.get(0) instanceof String outcome)) throw unavailable();
        return switch (outcome) {
            case "GRANTED", "DUPLICATE" -> {
                if (reply.size() != 3 || !(reply.get(1) instanceof String seq) || !identifier(seq)
                        || !(reply.get(2) instanceof String remaining) || !remaining.matches("0|[1-9][0-9]{0,6}")) {
                    throw unavailable();
                }
                yield outcome;
            }
            case "QUOTA_EXHAUSTED" -> throw new QuotaDenied(429, outcome, "该 API 本月额度已耗尽");
            case "APP_TOKEN_REVOKED", "APP_DISABLED", "DEVELOPER_DISABLED", "INSUFFICIENT_SCOPE" ->
                    throw new QuotaDenied(403, outcome, "应用、凭证或授权范围不可用");
            default -> throw new QuotaDenied(503, outcome, "V13 额度暂不可用");
        };
    }

    private static boolean identifier(String value) {
        return value.matches("[1-9][0-9]{0,15}");
    }

    static QuotaDenied unavailable() {
        return new QuotaDenied(503, "QUOTA_UNAVAILABLE", "V13 计量尚未就绪或授权结果不确定");
    }

    private static String loadScript() {
        try (var script = RedisQuotaAuthorization.class.getResourceAsStream("/v13/quota-grant.lua")) {
            if (script == null) throw new IllegalStateException("缺少 V13 授权脚本");
            return new String(script.readAllBytes(), StandardCharsets.UTF_8);
        } catch (IOException error) {
            throw new UncheckedIOException(error);
        }
    }
}
