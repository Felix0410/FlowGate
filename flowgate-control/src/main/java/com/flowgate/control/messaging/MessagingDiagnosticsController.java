package com.flowgate.control.messaging;

import com.flowgate.control.portal.PortalStore;
import java.util.*;
import org.springframework.amqp.rabbit.core.RabbitTemplate;
import org.springframework.beans.factory.ObjectProvider;
import org.springframework.beans.factory.annotation.Qualifier;
import org.springframework.web.bind.annotation.*;

/** 四条消息链的只读事实；Broker Ready与业务Consumed分别呈现，不从队列空推断业务成功。 */
@RestController
public class MessagingDiagnosticsController {
    private final PortalStore db;
    private final ObjectProvider<RabbitTemplate> api,legacy;
    public MessagingDiagnosticsController(PortalStore db,
        @Qualifier("apiUsageRabbitTemplate") ObjectProvider<RabbitTemplate> api,
        @Qualifier("legacyUsageRabbitTemplate") ObjectProvider<RabbitTemplate> legacy) {
        this.db=db;this.api=api;this.legacy=legacy;
    }
    private record EventChain(String outbox, String consumed, String business, String result, String replayAfter) {}
    private static final Map<String,EventChain> EVENT_CHAINS = Map.of(
            "legacy", new EventChain("fg_outbox_event","fg_consumed_event",
                    "JSON_UNQUOTE(JSON_EXTRACT(o.payload_json,'$.chargeId'))","NULL",
                    "TIMESTAMPADD(SECOND, :grace, o.next_attempt_at)"),
            "usage", new EventChain("fg_api_usage_outbox","fg_api_consumed_event","o.charge_id","NULL","o.next_attempt_at"),
            "commerce", new EventChain("fg_business_outbox","fg_business_event_consumed","o.aggregate_id","c.result","o.next_attempt_at"),
            "promotion", new EventChain("fg_promo_outbox","fg_promo_event_consumed","o.intent_id","c.result",
                    "TIMESTAMPADD(SECOND,300,o.next_attempt_at)"));
    @org.springframework.beans.factory.annotation.Value("${flowgate.async.replay-grace-seconds:300}")
    private int legacyGrace;

    @GetMapping("/admin/messaging/events")
    public Object events(@RequestParam String chain, @RequestParam(defaultValue="0") long afterId,
            @RequestParam(defaultValue="20") int limit, @RequestParam(required=false) String eventId,
            @RequestParam(required=false) String businessId, @RequestParam(required=false) String state) {
        com.flowgate.control.service.BusinessInputs.page(afterId,limit);
        var spec = EVENT_CHAINS.get(chain);
        if (spec==null) throw new IllegalArgumentException("UNKNOWN_EVENT_CHAIN");
        if (eventId!=null && !UUID.fromString(eventId).toString().equals(eventId))
            throw new IllegalArgumentException("INVALID_EVENT_ID");
        // 1. 业务标识按链解释为 chargeId、订单 ID 或意图 ID，SQL 结构由服务端固定。
        Object business = businessId;
        if (businessId!=null) {
            if ("legacy".equals(chain) || "usage".equals(chain)) {
                if (!UUID.fromString(businessId).toString().equals(businessId)) throw new IllegalArgumentException("INVALID_CHARGE_ID");
            } else {
                business = Long.parseLong(businessId);
                if ((long)business<=0) throw new IllegalArgumentException("INVALID_BUSINESS_ID");
            }
        }
        String exhausted = "o.status='FAILED' AND o.attempt_count>=8 AND c.event_id IS NULL";
        String promotable = "promotion".equals(chain) ? " OR ("+exhausted+")" : "";
        String grace = spec.replayAfter.replace(":grace",Integer.toString(legacyGrace));
        String eligible = "c.event_id IS NULL AND o.lease_owner IS NULL AND o.lease_until IS NULL AND "
                + "(o.status='SENT'"+promotable+") AND "+grace+"<=UTC_TIMESTAMP(3)";
        List<Object> params = new ArrayList<>();
        params.add(afterId);
        StringBuilder where = new StringBuilder(" WHERE o.id>?");
        if (eventId!=null) { where.append(" AND o.event_id=?"); params.add(eventId); }
        if (business!=null) { where.append(" AND ").append(spec.business).append("=?"); params.add(business); }
        if (state!=null) {
            switch (state) {
                case "REPLAY_CANDIDATE" -> where.append(" AND (").append(eligible).append(")");
                case "RETRY_EXHAUSTED" -> where.append(" AND ").append("promotion".equals(chain)?exhausted:"FALSE");
                case "CONSUMED" -> where.append(" AND c.event_id IS NOT NULL");
                case "NEW","SENT","LEASED","IN_FLIGHT","FAILED","FAILED_PERMANENT" -> {
                    where.append(" AND o.status=?"); params.add(state);
                }
                default -> throw new IllegalArgumentException("INVALID_EVENT_STATUS");
            }
        }
        params.add(limit);
        String display = "promotion".equals(chain) ? "CASE WHEN "+exhausted+" THEN 'RETRY_EXHAUSTED' ELSE o.status END" : "o.status";
        // 2. 候选只表示数据库时间已到。写入口复核进程冷却、原事件、权限与 CAS。
        return db.rows("""
            SELECT o.id,o.event_id,%s AS business_id,o.status AS raw_status,%s AS status,
                   o.attempt_count,o.last_error_code,c.consumed_at,%s AS consumer_result,
                   %s AS replay_available_at,(%s) AS replay_candidate
            FROM %s o LEFT JOIN %s c ON c.event_id=o.event_id
            """.formatted(spec.business,display,spec.result,grace,eligible,spec.outbox,spec.consumed)
                +where+" ORDER BY o.id LIMIT ?",params.toArray());
    }

    @GetMapping("/admin/messaging/diagnostics")
    public Object diagnostics() {
        var chains=new ArrayList<Map<String,Object>>();
        String[][] definitions={
            {"V11用量","fg_outbox_event","fg_consumed_event","flowgate.usage.legacy.aggregate","flowgate.usage.legacy.retry","flowgate.usage.legacy.poison"},
            {"V12 API用量","fg_api_usage_outbox","fg_api_consumed_event","flowgate.usage.v12.aggregate","flowgate.usage.v12.retry","flowgate.usage.v12.poison"},
            {"付款权益","fg_business_outbox","fg_business_event_consumed","flowgate.commerce.v12.orders","flowgate.commerce.v12.retry","flowgate.commerce.v12.poison"},
            {"促销意向","fg_promo_outbox","fg_promo_event_consumed","flowgate.commerce.v12.promo.intents","flowgate.commerce.v12.promo.retry","flowgate.commerce.v12.promo.poison"}
        };
        for(String[] d:definitions) {
            var row=new LinkedHashMap<String,Object>();row.put("chain",d[0]);
            try {
                // 1. 表名仅来自固定源码；缺表/OFF旧环境不执行不存在业务表的聚合。
                long installed=PortalStore.n(db.need("SELECT COUNT(*) amount FROM information_schema.tables WHERE table_schema=DATABASE() AND table_name IN (?,?)",d[1],d[2]),"amount");
                if(installed!=2){row.put("state","NOT_READY");chains.add(row);continue;}
                row.put("outbox",db.rows("SELECT status,COUNT(*) amount FROM "+d[1]+" GROUP BY status"));
                row.put("consumed",db.need("SELECT COUNT(*) amount FROM "+d[2]).get("amount"));
                if(d[1].equals("fg_promo_outbox"))row.put("retryExhausted",db.need("SELECT COUNT(*) amount FROM fg_promo_outbox o LEFT JOIN fg_promo_event_consumed c ON c.event_id=o.event_id WHERE o.status='FAILED' AND o.attempt_count>=8 AND c.event_id IS NULL").get("amount"));
                row.put("state","OBSERVED");
            }catch(org.springframework.dao.DataAccessException unavailable){row.put("state","UNKNOWN");}
            try {
                // 2. 被动声明只读现存队列，不偷偷建立拓扑；无消费者/未知连接与业务统计分开。
                var template=api.getIfAvailable();if(template==null)template=legacy.getIfAvailable();
                if(template==null)throw new IllegalStateException();
                row.put("broker",template.execute(channel->{var main=channel.queueDeclarePassive(d[3]);var retry=channel.queueDeclarePassive(d[4]);var poison=channel.queueDeclarePassive(d[5]);return Map.of("ready",main.getMessageCount(),"consumers",main.getConsumerCount(),"retry",retry.getMessageCount(),"poison",poison.getMessageCount(),"state","OBSERVED");}));
            }catch(RuntimeException unavailable){row.put("broker",Map.of("state","UNKNOWN"));}
            chains.add(row);
        }
        // 3. 这是手动有界诊断快照，不将跨查询的不同瞬间包装为完整RR对账或最终验收。
        return Map.of("chains",chains,"sampledAtUtc",java.time.Instant.now(),"note","队列Ready不含未ACK；SENT不等于Consumed，诊断不代替业务对账");
    }
}
