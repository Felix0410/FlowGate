package com.flowgate.control.commerce;

import com.flowgate.control.portal.*;
import com.flowgate.control.security.ApiFailure;
import com.flowgate.control.service.AuditService;
import java.util.*;
import org.springframework.stereotype.Service;
import org.springframework.transaction.*;
import org.springframework.transaction.support.TransactionTemplate;
import static com.flowgate.control.portal.PortalStore.*;

/** 业务消息独立于用量消息。持订单锁核验原始收据，权益、状态、消费标记同提交。 */
@Service
public class CommerceService {
    private final long started=System.nanoTime();private final PortalStore db;private final OrderService orders;private final EntitlementGrantService grants;private final V12Readiness apiReadiness;private final AuditService audit;private final TransactionTemplate tx;private final TransactionTemplate read;
    public CommerceService(PortalStore db,OrderService orders,EntitlementGrantService grants,AuditService audit,PlatformTransactionManager manager,V12Readiness apiReadiness){this.apiReadiness=apiReadiness;this.db=db;this.orders=orders;this.grants=grants;this.audit=audit;tx=new TransactionTemplate(manager);tx.setIsolationLevel(TransactionDefinition.ISOLATION_READ_COMMITTED);tx.setTimeout(8);read=new TransactionTemplate(manager);read.setReadOnly(true);read.setIsolationLevel(TransactionDefinition.ISOLATION_REPEATABLE_READ);read.setTimeout(4);}
    private ApiFailure conflict(){return new ApiFailure(409,"COMMERCE_EVENT_CONFLICT","业务事件与本地订单、收据或槽不一致");}
    public String process(String payload){orders.enabled();var event=CommerceEvent.parse(payload);return tx.execute(status->{
        var source=db.one("SELECT * FROM fg_business_outbox WHERE event_id=? AND aggregate_id=?",event.eventId(),event.orderId());
        if(source==null||!event.equals(CommerceEvent.parse(s(source,"payload_json")))||!event.type().equals(source.get("event_type"))||n(source,"event_version")!=1||n(source,"aggregate_revision")!=event.orderVersion())throw conflict();
        var order=orders.lock(db.need("SELECT * FROM fg_order WHERE id=?",event.orderId()));
        var receipt=db.one("SELECT * FROM fg_payment_record WHERE order_id=?",event.orderId());
        if(receipt==null||n(receipt,"amount_cents")!=n(order,"price_cents")||!"SIM".equals(receipt.get("provider")))throw conflict();
        var consumed=db.one("SELECT * FROM fg_business_event_consumed WHERE event_id=? OR aggregate_id=?",event.eventId(),event.orderId());
        if(consumed!=null){if(!event.eventId().equals(consumed.get("event_id"))||!event.fingerprint().equals(consumed.get("payload_sha256")))throw conflict();return "DUPLICATE";}
        String before=s(order,"status");
        if(Set.of("REFUNDED","CANCELLED","CLOSED_TIMEOUT").contains(before)){consumed(event,"IGNORED_TERMINAL");return "IGNORED_TERMINAL";}
        if("FULFILLED".equals(before)){var grant=db.one("SELECT id FROM fg_entitlement_grant WHERE source_type='PAID_ORDER' AND source_id=?",event.orderId());if(grant==null)throw conflict();consumed(event,"ALREADY_APPLIED");return "ALREADY_APPLIED";}if(!Set.of("PAID_PENDING_FULFILLMENT","FULFILLMENT_RETRY").contains(before))throw conflict();long slotVersion=orders.held(order);
        // 1. 已经过期的月份保留HELD与付款事实，进入人工检查；不能偷偷滚到下个月。
        boolean routeReady=true;try{apiReadiness.api(n(order,"api_id"));}catch(ApiFailure blocked){if(blocked.status>=500)throw blocked;routeReady=false;}
        if(!routeReady||!db.nowUtc().isBefore(OrderService.instant(order,"expires_at"))){db.update("UPDATE fg_order SET status='FULFILLMENT_REVIEW',version=version+1 WHERE id=?",event.orderId());orders.transition(event.orderId(),before,"FULFILLMENT_REVIEW","WORKER",null,routeReady?"PERIOD_EXPIRED_REVIEW":"API_NOT_READY_REVIEW");}
        else{
            grants.grant("PAID_ORDER",event.orderId(),n(order,"application_id"),n(order,"api_id"),s(order,"period_yyyymm"),n(order,"units_snapshot"),OrderService.instant(order,"effective_at"),OrderService.instant(order,"expires_at"));
            if(db.update("UPDATE fg_api_entitlement_slot SET state='GRANTED',version=version+1 WHERE application_id=? AND api_id=? AND period_yyyymm=? AND state='HELD' AND holder_type='ORDER' AND holder_id=? AND version=?",order.get("application_id"),order.get("api_id"),order.get("period_yyyymm"),event.orderId(),slotVersion)!=1)throw conflict();
            db.update("UPDATE fg_order SET status='FULFILLED',version=version+1 WHERE id=?",event.orderId());orders.transition(event.orderId(),before,"FULFILLED","WORKER",null,"ENTITLEMENT_GRANTED");
        }
        // 2. 唯一Grant与消费标记都受同一应用锁保护，提交之前绝不ACK。
        consumed(event,"APPLIED");return "CONSUMED";
    });}
    private void consumed(CommerceEvent event,String result){db.update("INSERT INTO fg_business_event_consumed(event_id,aggregate_id,payload_sha256,result) VALUES(?,?,?,?)",event.eventId(),event.orderId(),event.fingerprint(),result);}
    public List<Map<String,Object>> claim(int limit){orders.enabled();return tx.execute(status->{var rows=db.rows("SELECT * FROM fg_business_outbox WHERE (status IN ('NEW','FAILED') AND next_attempt_at<=UTC_TIMESTAMP(3)) OR (status='IN_FLIGHT' AND lease_until<UTC_TIMESTAMP(3)) ORDER BY id LIMIT ? FOR UPDATE SKIP LOCKED",Math.min(2,Math.max(1,limit)));for(var row:rows){String owner=UUID.randomUUID().toString();db.update("UPDATE fg_business_outbox SET status='IN_FLIGHT',lease_owner=?,lease_until=DATE_ADD(UTC_TIMESTAMP(3),INTERVAL 30 SECOND),attempt_count=attempt_count+1 WHERE id=?",owner,row.get("id"));row.put("lease_owner",owner);}return rows;});}
    public void sent(Map<String,Object> row){db.update("UPDATE fg_business_outbox SET status='SENT',lease_owner=NULL,lease_until=NULL,last_error_code=NULL,next_attempt_at=DATE_ADD(UTC_TIMESTAMP(3),INTERVAL 300 SECOND) WHERE id=? AND status='IN_FLIGHT' AND lease_owner=?",row.get("id"),row.get("lease_owner"));}
    public void failed(Map<String,Object> row){failed(row,false);}
    public void failed(Map<String,Object> row,boolean permanent){db.update("UPDATE fg_business_outbox SET status=?,lease_owner=NULL,lease_until=NULL,last_error_code=?,next_attempt_at=DATE_ADD(UTC_TIMESTAMP(3),INTERVAL LEAST(30,POW(2,LEAST(attempt_count,5))) SECOND) WHERE id=? AND status='IN_FLIGHT' AND lease_owner=?",permanent?"FAILED_PERMANENT":"FAILED",permanent?"INVALID_OUTBOX_PERMANENT":"RABBIT_PUBLISH_UNAVAILABLE",row.get("id"),row.get("lease_owner"));}
    public Object adminOrders(long after,int limit,String state){orders.enabled();if(state!=null&&!Set.of("PENDING_PAYMENT","PAID_PENDING_FULFILLMENT","FULFILLMENT_RETRY","FULFILLMENT_REVIEW","FULFILLED","CANCELLED","CLOSED_TIMEOUT","REFUNDED").contains(state))throw new IllegalArgumentException("INVALID_ORDER_STATUS");com.flowgate.control.service.BusinessInputs.page(after,limit);return db.rows("SELECT id,order_no,principal_id,application_id,api_id,period_yyyymm,price_cents,units_snapshot,status,expires_at,created_at FROM fg_order WHERE id>? AND (? IS NULL OR status=?) ORDER BY id LIMIT ?",after,state,state,limit);}
    public Object events(long after,int limit){orders.enabled();com.flowgate.control.service.BusinessInputs.page(after,limit);return db.rows("SELECT o.id,o.event_id,o.aggregate_id,o.status,o.attempt_count,o.last_error_code,o.next_attempt_at,c.consumed_at FROM fg_business_outbox o LEFT JOIN fg_business_event_consumed c ON c.event_id=o.event_id WHERE o.id>? ORDER BY o.id LIMIT ?",after,limit);}
    public Object replay(String id,long actor){orders.enabled();if(System.nanoTime()-started<java.util.concurrent.TimeUnit.SECONDS.toNanos(300))throw new ApiFailure(409,"REPLAY_COOLDOWN","进程启动后300秒内禁止重排");if(!UUID.fromString(id).toString().equals(id))throw new IllegalArgumentException();return tx.execute(status->{var row=db.need("SELECT o.*,c.event_id AS consumed,(o.next_attempt_at<=UTC_TIMESTAMP(3)) AS waited FROM fg_business_outbox o LEFT JOIN fg_business_event_consumed c ON c.event_id=o.event_id WHERE o.event_id=? FOR UPDATE",id);
        if(!"SENT".equals(row.get("status"))||row.get("consumed")!=null||n(row,"waited")!=1)throw new ApiFailure(409,"REPLAY_NOT_ELIGIBLE","仅SENT超过300秒且未消费事件可重排");
        if(db.update("UPDATE fg_business_outbox SET status='NEW',next_attempt_at=UTC_TIMESTAMP(3) WHERE id=? AND status='SENT'",row.get("id"))!=1)throw conflict();audit.record(actor,"REPLAY_COMMERCE_EVENT","commerce",id,null,"原事件补投；不重复模拟付款");return Map.of("status","QUEUED","eventId",id);
    });}
    public Object adminDetail(String orderNo){orders.enabled();var row=db.need("SELECT principal_id FROM fg_order WHERE order_no=?",orderNo);return orders.detail(n(row,"principal_id"),orderNo);}
    public Object reconcile(java.time.LocalDate day) {
        orders.enabled();
        try {
            return read.execute(status -> reconcileSnapshot(day));
        } catch (org.springframework.dao.QueryTimeoutException | TransactionTimedOutException timeout) {
            return Map.of("status","UNKNOWN","complete",false,"dayUtc",day.toString(),
                    "reason","全局订单快照检查超过读取时限，请重新检查");
        }
    }

    private Object reconcileSnapshot(java.time.LocalDate day) {
        var asOf = db.nowUtc();
        // 1. 在同一短时只读快照，以数据库联接核对每单收据、Slot、Grant、余额和用量。
        var counts = db.need("""
            SELECT COUNT(*) orders,
              COALESCE(SUM(o.status IN ('PAID_PENDING_FULFILLMENT','FULFILLMENT_RETRY')),0) pending,
              COALESCE(SUM(o.status='FULFILLMENT_REVIEW'),0) review,
              COALESCE(SUM(CASE WHEN
                ((o.status IN ('PAID_PENDING_FULFILLMENT','FULFILLMENT_RETRY','FULFILLMENT_REVIEW','FULFILLED','REFUNDED'))
                    <> (p.id IS NOT NULL))
                OR (p.id IS NOT NULL AND p.amount_cents<>o.price_cents)
                OR ((o.status='REFUNDED') <> (r.id IS NOT NULL))
                OR (r.id IS NOT NULL AND r.amount_cents<>o.price_cents)
                OR ((p.id IS NOT NULL) <> (EXISTS(SELECT 1 FROM fg_business_outbox x WHERE x.aggregate_id=o.id)))
                OR (o.status IN ('PENDING_PAYMENT','PAID_PENDING_FULFILLMENT','FULFILLMENT_RETRY','FULFILLMENT_REVIEW')
                    AND NOT (COALESCE(k.holder_type='ORDER' AND k.holder_id=o.id AND k.state='HELD',FALSE)))
                OR (o.status='FULFILLED' AND g.id IS NULL)
                OR (g.id IS NOT NULL AND (
                    o.status NOT IN ('FULFILLED','REFUNDED') OR g.application_id<>o.application_id
                    OR g.api_id<>o.api_id OR g.period_yyyymm<>o.period_yyyymm OR g.units<>o.units_snapshot
                    OR NOT COALESCE(k.holder_type='ORDER' AND k.holder_id=o.id AND k.state='GRANTED',FALSE)
                    OR s.id IS NULL OR b.id IS NULL OR s.units_snapshot<>o.units_snapshot
                    OR s.application_id<>o.application_id OR s.api_id<>o.api_id OR s.period_yyyymm<>o.period_yyyymm
                    OR b.application_id<>o.application_id OR b.api_id<>o.api_id OR b.period_yyyymm<>o.period_yyyymm
                    OR b.total_units<>o.units_snapshot OR (o.status='REFUNDED' AND s.status<>'SUSPENDED')
                    OR b.total_units-b.remaining_units<>(SELECT COALESCE(SUM(l.units),0)
                       FROM fg_api_quota_ledger l WHERE l.application_id=o.application_id
                         AND l.api_id=o.api_id AND l.period_yyyymm=o.period_yyyymm)
                )) THEN 1 ELSE 0 END),0) gaps
            FROM fg_order o
            LEFT JOIN fg_payment_record p ON p.order_id=o.id
            LEFT JOIN fg_simulated_refund r ON r.order_id=o.id
            LEFT JOIN fg_api_entitlement_slot k ON k.application_id=o.application_id
                    AND k.api_id=o.api_id AND k.period_yyyymm=o.period_yyyymm
            LEFT JOIN fg_entitlement_grant g ON g.source_type='PAID_ORDER' AND g.source_id=o.id
            LEFT JOIN fg_api_subscription s ON s.grant_id=g.id
            LEFT JOIN fg_api_quota_balance b ON b.subscription_id=s.id
            """);
        // 2. 反向检查确保没有订单的 Slot、Grant 或重复支付事件也进入结果。
        long gaps = n(counts,"gaps") + n(db.need("""
            SELECT (SELECT COUNT(*) FROM fg_api_entitlement_slot k LEFT JOIN fg_order o ON o.id=k.holder_id
                    WHERE k.holder_type='ORDER' AND (o.id IS NULL OR k.application_id<>o.application_id
                      OR k.api_id<>o.api_id OR k.period_yyyymm<>o.period_yyyymm
                      OR o.status IN ('CANCELLED','CLOSED_TIMEOUT') OR (o.status='REFUNDED' AND k.state='HELD')))
                 + (SELECT COUNT(*) FROM fg_entitlement_grant g LEFT JOIN fg_order o ON o.id=g.source_id
                    WHERE g.source_type='PAID_ORDER' AND o.id IS NULL)
                 + (SELECT COUNT(*) FROM (SELECT aggregate_id FROM fg_business_outbox
                     GROUP BY aggregate_id HAVING COUNT(*)>1) duplicate) AS gaps
            """),"gaps");
        // 3. 指纹按原事件解析器校验。主键分页仅持有当前批的数据。
        long cursor = 0;
        while (true) {
            var page = db.rows("""
                SELECT x.id,x.event_id,x.aggregate_id,x.aggregate_revision,x.payload_json,
                       c.aggregate_id AS consumed_order,c.payload_sha256,o.status AS order_status
                FROM fg_business_outbox x JOIN fg_order o ON o.id=x.aggregate_id
                LEFT JOIN fg_business_event_consumed c ON c.event_id=x.event_id
                WHERE x.id>? ORDER BY x.id LIMIT 256
                """,cursor);
            for (var row : page) {
                cursor = n(row,"id");
                try {
                    var event = CommerceEvent.parse(s(row,"payload_json"));
                    boolean consumed = row.get("consumed_order")!=null;
                    if (!event.eventId().equals(row.get("event_id")) || event.orderId()!=n(row,"aggregate_id")
                            || event.orderVersion()!=n(row,"aggregate_revision")
                            || (consumed && (event.orderId()!=n(row,"consumed_order")
                                || !event.fingerprint().equals(row.get("payload_sha256"))))
                            || (!consumed && "FULFILLED".equals(row.get("order_status")))) gaps++;
                } catch (IllegalArgumentException invalid) {
                    gaps++;
                }
            }
            if (page.size()<256) break;
        }
        long pending = n(counts,"pending"), review = n(counts,"review");
        boolean current = !day.isBefore(asOf.atZone(java.time.ZoneOffset.UTC).toLocalDate());
        return Map.ofEntries(Map.entry("status",gaps>0?"INTEGRITY_GAP":review>0?"REVIEW":pending>0?"PENDING":current?"PROVISIONAL":"MATCH"),
                Map.entry("dayUtc",day.toString()),Map.entry("scope","全局订单完整性，不作为按日资金结算"),
                Map.entry("checked",n(counts,"orders")),Map.entry("complete",true),Map.entry("asOfUtc",asOf),
                Map.entry("orders",n(counts,"orders")),Map.entry("integrityGaps",gaps),
                Map.entry("paidPending",pending),Map.entry("review",review),Map.entry("simulationOnly",true));
    }
}
