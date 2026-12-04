package com.flowgate.control.quota;

import com.flowgate.contract.QuotaGrantEvent;
import com.flowgate.contract.QuotaSettlementBatch;
import com.flowgate.contract.SnapshotCodec;
import com.flowgate.control.messaging.RabbitDelivery;
import com.flowgate.control.portal.PortalStore;
import io.lettuce.core.ClientOptions;
import io.lettuce.core.RedisClient;
import io.lettuce.core.RedisURI;
import io.lettuce.core.ScriptOutputType;
import io.lettuce.core.api.StatefulRedisConnection;
import jakarta.annotation.PreDestroy;
import java.io.IOException;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.UUID;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.atomic.AtomicBoolean;
import org.slf4j.Logger;
import org.slf4j.LoggerFactory;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.scheduling.annotation.Scheduled;
import org.springframework.stereotype.Component;
import static com.flowgate.control.portal.PortalStore.n;

@Component
@ConditionalOnProperty(name={"FLOWGATE_V12_ASYNC_ENABLED","FLOWGATE_V13_SETTLEMENT_ENABLED"}, havingValue="true")
public class QuotaEventRelay {
    private static final Logger LOG = LoggerFactory.getLogger(QuotaEventRelay.class);
    private static final String CHECKPOINT = script("quota-checkpoint.lua");
    private static final String FREEZE = script("quota-freeze.lua");
    private final PortalStore db;
    private final RabbitTemplate rabbit;
    private final QuotaReconcileStore recovery;
    private final RedisClient client = RedisClient.create();
    private final RedisURI uri;
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final AtomicBoolean running = new AtomicBoolean();
    private final String owner = UUID.randomUUID().toString();
    private StatefulRedisConnection<String,String> connection;
    private String approvedRunId;
    private long connectionRetryAt;

    public QuotaEventRelay(PortalStore db, QuotaReconcileStore recovery, @Qualifier("apiUsageRabbitTemplate") RabbitTemplate rabbit,
            @Value("${FG_REDIS_HOST:127.0.0.1}") String host, @Value("${FG_REDIS_PORT:6379}") int port,
            @Value("${FG_REDIS_PASSWORD:}") String password, @Value("${FG_REDIS_DATABASE:0}") int database) {
        this.db = db;
        this.rabbit = rabbit;
        this.recovery = recovery;
        var builder = RedisURI.Builder.redis(host,port).withDatabase(database).withTimeout(Duration.ofSeconds(2));
        if (!password.isEmpty()) builder.withPassword(password.toCharArray());
        this.uri = builder.build();
        client.setOptions(ClientOptions.builder().autoReconnect(false)
                .disconnectedBehavior(ClientOptions.DisconnectedBehavior.REJECT_COMMANDS).build());
    }

    @Scheduled(fixedDelayString="${flowgate.quota.v13.relay-delay-ms:50}")
    public void schedule() {
        if (!worker.isShutdown() && running.compareAndSet(false,true)) worker.execute(() -> {
            try {
                poll();
            } catch (RuntimeException offline) {
                LOG.debug("V13 Relay 暂不可用，保留所有 Redis 授权事件");
            } finally {
                running.set(false);
            }
        });
    }

    private void poll() {
        var state = db.need("SELECT runtime_generation,status,approved_redis_run_id FROM fg_quota_recovery_state WHERE id=1");
        String runId = (String)state.get("approved_redis_run_id");
        if (runId == null || !List.of("READY","RECOVERING").contains(state.get("status"))) return;
        long generation = n(state,"runtime_generation");
        // 1. 只从索引枚举到期池。一个租约只发送一批，慢池不会无限占用轮转。
        var candidates = db.rows("""
                SELECT id FROM fg_api_quota_reservation
                WHERE status IN ('ACTIVE','DRAINING','FROZEN') AND next_due_at<=UTC_TIMESTAMP(3)
                  AND runtime_generation=? AND (relay_lease_until IS NULL OR relay_lease_until<=UTC_TIMESTAMP(3))
                ORDER BY next_due_at,id LIMIT 8
                """,generation);
        if (candidates.isEmpty()) return;
        var redis = verified(runId).sync();
        for (var candidate : candidates) {
            long id = n(candidate,"id");
            if (db.update("""
                    UPDATE fg_api_quota_reservation SET relay_owner=?,relay_fence=relay_fence+1,
                        relay_lease_until=TIMESTAMPADD(SECOND,20,UTC_TIMESTAMP(3))
                    WHERE id=? AND runtime_generation=? AND status IN ('ACTIVE','DRAINING','FROZEN')
                        AND (relay_lease_until IS NULL OR relay_lease_until<=UTC_TIMESTAMP(3))
                        AND next_due_at<=UTC_TIMESTAMP(3)
                    """,owner,id,generation) != 1) continue;
            var row = db.need("SELECT * FROM fg_api_quota_reservation WHERE id=?",id);
            if (!owner.equals(row.get("relay_owner"))) continue;
            long fence = n(row,"relay_fence");
            long delayMicros = 100000;
            try {
                var batch = readBatch(redis,row,generation,runId);
                if (batch != null) {
                    var payload = SnapshotCodec.JSON.writeValueAsString(batch);
                    if (payload.getBytes(StandardCharsets.UTF_8).length > QuotaSettlementBatch.MAX_BYTES) {
                        throw new IllegalArgumentException("V13 批次超出封装限制");
                    }
                    RabbitDelivery.confirmed(rabbit,QuotaRabbitConfiguration.EXCHANGE,QuotaRabbitConfiguration.ROUTE,
                            payload,id + ":" + batch.firstSeq() + ":" + batch.lastSeq(),0);
                } else {
                    delayMicros = 1000000;
                }
            } catch (IllegalArgumentException damaged) {
                freeze(redis,row,generation,runId,fence);
                delayMicros = 5000000;
            } catch (Exception retry) {
                delayMicros = 5000000;
                LOG.debug("V13 批次发布暂不可用，后续从 DB 水位补投");
            } finally {
                // 2. Confirm 只确认 Broker 接收。下一轮仍从 DB 已提交的连续水位出发。
                db.update("""
                        UPDATE fg_api_quota_reservation SET relay_owner=NULL,relay_lease_until=NULL,
                            next_due_at=TIMESTAMPADD(MICROSECOND,?,UTC_TIMESTAMP(3))
                        WHERE id=? AND relay_owner=? AND relay_fence=? AND runtime_generation=?
                        """,delayMicros,id,owner,fence,generation);
            }
        }
    }

    private QuotaSettlementBatch readBatch(io.lettuce.core.api.sync.RedisCommands<String,String> redis,
            Map<String,Object> reservation, long generation, String runId) {
        long id = n(reservation,"id");
        long epoch = n(reservation,"epoch");
        long settled = n(reservation,"settled_seq");
        String key = "fg:v13:quota:" + id;
        String result = redis.eval(CHECKPOINT,ScriptOutputType.VALUE,new String[]{"fg:v13:runtime",key},
                Long.toString(generation),runId,Long.toString(epoch),Long.toString(id),Long.toString(settled));
        if ("STALE_CHECKPOINT".equals(result)) return null;
        if (!"CHECKPOINTED".equals(result)) throw new IllegalArgumentException("V13 连续水位无法确认");
        String raw = redis.hget(key,"next_seq");
        if (raw == null) throw new IllegalArgumentException("V13 缺失 Redis 水位");
        long last = Long.parseLong(raw);
        if (last == settled) return null;
        if (last < settled) throw new IllegalArgumentException("V13 水位回退");

        List<String> fields = new ArrayList<>();
        for (long seq = settled + 1; seq <= Math.min(last,settled + QuotaSettlementBatch.MAX_EVENTS); seq++) {
            fields.add("event:" + seq);
        }
        var events = new ArrayList<QuotaGrantEvent>();
        for (var value : redis.hmget(key,fields.toArray(String[]::new))) {
            if (!value.hasValue()) {
                // 3. 另一个消费事务可能已经结算并清理；先确认 DB 已推进，缺口本身不能跳过。
                var current = db.need("SELECT settled_seq FROM fg_api_quota_reservation WHERE id=?",id);
                if (n(current,"settled_seq") > settled) return null;
                throw new IllegalArgumentException("V13 未结算授权存在缺口");
            }
            var event = QuotaGrantEvent.fromRedis(value.getValue());
            if (event.reservationId() != id || event.epoch() != epoch || event.runtimeGeneration() != generation
                    || event.eventSeq() != settled + events.size() + 1) throw new IllegalArgumentException("V13 事件池不匹配");
            events.add(event);
        }
        return QuotaSettlementBatch.of(events);
    }

    private void freeze(io.lettuce.core.api.sync.RedisCommands<String,String> redis,
            Map<String,Object> row, long generation, String runId, long fence) {
        long id = n(row,"id");
        long epoch = n(row,"epoch");
        var lease = db.one("""
                SELECT id FROM fg_api_quota_reservation WHERE id=? AND relay_owner=? AND relay_fence=?
                    AND runtime_generation=? AND relay_lease_until>UTC_TIMESTAMP(3)
                """,id,owner,fence,generation);
        if (lease == null) return;
        List<Object> frozen = redis.eval(FREEZE,ScriptOutputType.MULTI,
                new String[]{"fg:v13:runtime","fg:v13:quota:" + id},Long.toString(generation),runId,
                Long.toString(epoch),Long.toString(id));
        Long finalSeq = frozen.size() == 2 && "FROZEN".equals(frozen.get(0))
                ? Long.valueOf((String)frozen.get(1)) : null;
        recovery.recordGap(id,owner,fence,generation,finalSeq);
        LOG.warn("V13 Redis 授权账本完整性异常，reservationId={}",id);
    }

    private StatefulRedisConnection<String,String> verified(String runId) {
        if (connection != null && connection.isOpen() && runId.equals(approvedRunId)) return connection;
        if (connectionRetryAt != 0 && System.nanoTime() - connectionRetryAt < 0) {
            throw new IllegalStateException("等待下一次认可连接检查");
        }
        if (connection != null) {
            var previous = connection;
            connection = null;
            if (previous.isOpen()) previous.close();
        }
        StatefulRedisConnection<String,String> next = null;
        try {
            next = client.connect(uri);
            if (next.sync().info("server").lines().noneMatch(("run_id:" + runId)::equals)) {
                throw new IllegalStateException("V13 Redis 实例未经认可");
            }
            connection = next;
            approvedRunId = runId;
            connectionRetryAt = 0;
            return next;
        } catch (RuntimeException failure) {
            // 连接失败回退，避免未获认可的新实例被 Relay 反复建立连接。
            if (next != null) next.closeAsync();
            connectionRetryAt = System.nanoTime() + Duration.ofSeconds(2).toNanos();
            throw failure;
        }
    }

    @PreDestroy
    void shutdown() {
        worker.shutdownNow();
        client.shutdown();
    }

    private static String script(String filename) {
        try (var source = QuotaEventRelay.class.getResourceAsStream("/v13/" + filename)) {
            if (source == null) throw new IllegalStateException("缺少额度 Lua 脚本");
            return new String(source.readAllBytes(),StandardCharsets.UTF_8);
        } catch (IOException failure) {
            throw new UncheckedIOException(failure);
        }
    }
}
