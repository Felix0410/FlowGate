#!/usr/bin/env python3
"""V12-E2 MySQL/Redis boundary fixtures, restricted to the explicitly supplied D-style test owner."""
import argparse
import hashlib
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from v12_d_lab import Lab, c

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner', required=True)
parser.add_argument('--capacity', type=int, default=99000)
parser.add_argument('--verify-snapshot',action='store_true')
args = parser.parse_args()
if args.capacity < 10001 or args.capacity > 100000:
    raise SystemExit('capacity 须为 10001..100000')
lab = Lab()
if lab.state['owner'] != args.owner or lab.state['project'] != 'flowgate-v11-demo-' + args.owner[:12]:
    raise SystemExit('指定 owner 不属于此隔离候选')
lab.container('mysql')
lab.container('redis')

# 1. 安装两次，验证可重试性。数据量固定、批次分开，所有 SQL 仅投向已核验 owner。
migration = (c.ROOT/'sql/flowgate-v12-e2.sql').read_text()
lab.sql(migration,True)
lab.sql(migration,True)
indexes = lab.sql("""SELECT DISTINCT index_name FROM information_schema.statistics
                    WHERE table_schema=DATABASE() AND index_name LIKE 'ix_e2_%' ORDER BY index_name""")
assert indexes.splitlines()==['ix_e2_promo_intent_page','ix_e2_usage_event_day'],indexes

def report(path):
    began = time.monotonic()
    value = lab.request(path,lab.admin)
    return value,round(time.monotonic()-began,3)

if args.verify_snapshot:
    # 跨日消费仍归原事件 UTC 日。指纹按生产事件字段顺序构造。
    original = '2026-10-27'
    lab.sql("""
        INSERT INTO fg_api_consumed_event(event_id,charge_id,payload_sha256,consumed_at)
        SELECT o.event_id,o.charge_id,SHA2(CONCAT('{"version":12,"eventType":"USAGE_GRANTED_V12",',
            '"eventId":"',o.event_id,'","chargeId":"',o.charge_id,'","applicationId":',l.application_id,
            ',"apiId":',l.api_id,',"periodUtc":"202610","units":1,"eventTime":"2026-10-27T23:59:59Z"}'),256),
            '2026-10-28 00:00:01'
        FROM fg_api_usage_outbox o JOIN fg_api_quota_ledger l ON l.charge_id=o.charge_id
        WHERE o.event_id='e2000001-0000-4000-8000-000000000001';
        INSERT INTO fg_api_usage_daily(day_utc,application_id,api_id,authorized_units,grant_count)
         SELECT '2026-10-27',application_id,api_id,1,1 FROM fg_api_quota_ledger
         WHERE charge_id='e2000001-0000-4000-8000-000000000001'
        """,True)
    original_report,_ = report('/admin/market/reconciliation?day='+original)
    next_report,_ = report('/admin/market/reconciliation?day=2026-10-28')
    assert original_report['consumedGrants']==1 and original_report['status']=='PENDING',original_report
    assert next_report['consumedGrants']==0 and next_report['status']=='MATCH',next_report
    activity=int(lab.sql("SELECT MAX(id) FROM fg_promotion WHERE name LIKE 'E2 capacity %'"))
    path=f'/admin/promotions/{activity}/reconciliation'
    with ThreadPoolExecutor(max_workers=1) as pool:
        before=time.monotonic()
        reading=pool.submit(report,path)
        time.sleep(.2)
        lab.sql(f'UPDATE fg_promo_stock SET reserved=1 WHERE promotion_id={activity}',True)
        update_finished=round(time.monotonic()-before,3)
        snapshot,elapsed=reading.result()
    changed,_=report(path)
    try:
        assert update_finished<elapsed,(update_finished,elapsed)
        assert snapshot['expectedReserved']==0 and snapshot['integrityGaps']==0,snapshot
        assert changed['status']=='INTEGRITY_GAP' and changed['reserved']==1,changed
    finally:
        lab.sql(f'UPDATE fg_promo_stock SET reserved=0 WHERE promotion_id={activity}',True)

    # 班次权限使用 D0 创建的真实 OPERATOR / VIEWER 凭证。
    row = lab.request('/admin/messaging/events?chain=promotion&limit=1',lab.admin)[0]
    for role in ('operator','viewer'):
        token=lab.request('/admin/auth/login',body={'username':'b-'+role,'password':lab.browser['password']})['token']
        for chain in ('legacy','usage','commerce','promotion'):
            lab.request('/admin/messaging/events?limit=1&chain='+chain,token)
        lab.request('/admin/promotions/events/'+row['event_id']+'/replay',token,{},403)
    lab.request('/internal/snapshots/current',expected=401)
    use_plan=lab.sql("""EXPLAIN ANALYZE SELECT /*+ INDEX(o ix_e2_usage_event_day) */ o.id
        FROM fg_api_usage_outbox o
        WHERE CAST(LEFT(JSON_UNQUOTE(JSON_EXTRACT(o.payload_json,'$.eventTime')),10) AS CHAR(10) CHARACTER SET ascii)
          ='2026-10-27' AND o.id>0 ORDER BY o.id LIMIT 256""")
    promo_plan=lab.sql(f"""EXPLAIN ANALYZE SELECT /*+ INDEX(i ix_e2_promo_intent_page) */ i.id
        FROM fg_promo_purchase_intent i WHERE i.promotion_id={activity} AND i.id>0 ORDER BY i.id LIMIT 256""")
    assert 'using ix_e2_usage_event_day' in use_plan and 'using ix_e2_promo_intent_page' in promo_plan
    mysql=lab.container('mysql')
    resources=c.command(['docker','stats','--no-stream','--format','{{.MemUsage}}',mysql],timeout=20)
    lab.save('v12-e2-snapshot.json',{'exitCode':0,'lateConsumptionOriginalDay':True,'snapshotCount':snapshot['checked'],
        'snapshotHttpSeconds':elapsed,'concurrentWriteCompletedSeconds':update_finished,
        'snapshotGapBefore':snapshot['integrityGaps'],'snapshotGapAfter':changed['integrityGaps'],
        'usagePlan':use_plan,'promotionPlan':promo_plan,'mysqlMemorySample':resources,'rolesReadAllWrite403':True})
    print('E2_SNAPSHOT_PASS',flush=True)
    raise SystemExit(0)

order = lab.sql('SELECT MIN(id) FROM fg_order')
before, _ = report('/admin/commerce/reconciliation')
assert before['integrityGaps']==0,before
run = secrets.token_hex(4)
numbers = """SET SESSION cte_max_recursion_depth=100001;
CREATE TEMPORARY TABLE e2_numbers(n INT PRIMARY KEY);
INSERT INTO e2_numbers WITH RECURSIVE nums(n) AS (
 SELECT 1 UNION ALL SELECT n+1 FROM nums WHERE n<@e2_limit
) SELECT n FROM nums;
"""
commerce_results = []
for target in (1000,1001):
    size = target - int(lab.sql('SELECT COUNT(*) FROM fg_order'))
    lab.sql(f'SET @e2_limit={size};'+numbers+f"""
      INSERT INTO fg_order(order_no,principal_id,developer_id,application_id,api_id,sku_id,
        period_yyyymm,sku_revision,price_cents,units_snapshot,client_request_id,request_fingerprint,
        status,pay_deadline_at,effective_at,expires_at)
      SELECT CONCAT('e2-{run}-',UUID()),principal_id,developer_id,application_id,api_id,sku_id,
        period_yyyymm,sku_revision,price_cents,units_snapshot,CONCAT('e2-',UUID()),request_fingerprint,
        'CANCELLED',pay_deadline_at,effective_at,expires_at
      FROM fg_order JOIN e2_numbers WHERE id={order}
    """,True)
    value,elapsed = report('/admin/commerce/reconciliation')
    assert value['orders']==target and value['integrityGaps']==0,value
    commerce_results.append({'orders':target,'httpSeconds':elapsed})

# 2. 创建真实反向孤儿，再撤回本次合成数据。无订单的 Slot 与 Grant 都必须被发现。
token = lab.portal()
app = lab.app(token,'E2 reconciliation fixture')['id']
api = int(lab.sql(f'SELECT api_id FROM fg_order WHERE id={order}'))
period = lab.sql(f'SELECT period_yyyymm FROM fg_order WHERE id={order}')
lab.sql(f"""INSERT INTO fg_api_entitlement_slot(application_id,api_id,period_yyyymm,state,holder_type,holder_id)
 VALUES({app},{api},'{period}','HELD','ORDER',9223372036854775807);
 INSERT INTO fg_entitlement_grant(source_type,source_id,application_id,api_id,period_yyyymm,units)
 VALUES('PAID_ORDER',9223372036854775807,{app},{api},'{period}',1)""",True)
broken, _ = report('/admin/commerce/reconciliation')
assert broken['status']=='INTEGRITY_GAP' and broken['integrityGaps']>=2,broken
lab.sql(f"""DELETE FROM fg_api_entitlement_slot WHERE application_id={app} AND holder_id=9223372036854775807;
 DELETE FROM fg_entitlement_grant WHERE application_id={app} AND source_id=9223372036854775807""",True)

# 3. 使用不同 UTC 日，拨出缺失消费事实的一条历史事件，避免执行定时发布。
usage_results = []
day = '2026-10-27'
ledger = int(lab.sql('SELECT MIN(id) FROM fg_api_quota_ledger'))
for offset, count in [(0,10000),(10000,1)]:
    lab.sql(f'SET @e2_limit={count};'+numbers+f"""
      INSERT INTO fg_api_quota_ledger(charge_id,request_fingerprint,application_id,principal_id,
        credential_generation,api_id,route_id,applied_version,policy_id,period_yyyymm,units,remaining_units_after,created_at)
      SELECT CONCAT('e2000001-0000-4000-8000-',LOWER(LPAD(HEX(n+{offset}),12,'0'))),
        l.request_fingerprint,{app},l.principal_id,l.credential_generation,l.api_id,l.route_id,
        l.applied_version,l.policy_id,'202610',1,0,'{day} 23:59:59'
      FROM fg_api_quota_ledger l JOIN e2_numbers WHERE l.id={ledger};
      INSERT INTO fg_api_usage_outbox(event_id,charge_id,payload_json,status,created_at)
      SELECT charge_id,charge_id,CONCAT('{{"version":12,"eventType":"USAGE_GRANTED_V12","eventId":"',charge_id,
        '","chargeId":"',charge_id,'","applicationId":',application_id,',"apiId":',api_id,
        ',"periodUtc":"202610","units":1,"eventTime":"{day}T23:59:59Z"}}'),'SENT','{day} 23:59:59'
      FROM fg_api_quota_ledger l JOIN e2_numbers
        ON l.charge_id=CONCAT('e2000001-0000-4000-8000-',LOWER(LPAD(HEX(n+{offset}),12,'0')))
    """,True)
    value,elapsed = report('/admin/market/reconciliation?day='+day)
    assert value['status']=='PENDING' and value['checked']==offset+count and value['integrityGaps']==0,value
    usage_results.append({'events':offset+count,'httpSeconds':elapsed})
next_day,_ = report('/admin/market/reconciliation?day=2026-10-28')
assert next_day['checked']==0 and next_day['status']=='MATCH',next_day
event_plan = lab.sql("""EXPLAIN SELECT o.id FROM fg_api_usage_outbox o
 WHERE CAST(LEFT(JSON_UNQUOTE(JSON_EXTRACT(o.payload_json,'$.eventTime')),10) AS CHAR(10) CHARACTER SET ascii)='2026-10-27'
 AND o.id>0 ORDER BY o.id LIMIT 256""")

# 4. 大活动使用真实外键及终态 Outbox 结构，无模拟订单或库存扣减。
activity = lab.promotion('E2 capacity '+run,100000)['id']
for offset in range(0,args.capacity,10000):
    batch = min(10000,args.capacity-offset)
    lab.sql(f'SET @e2_limit={batch};'+numbers+f"""
      INSERT INTO fg_principal(username,principal_type,role,scopes_json,enabled)
      SELECT CONCAT('e2-cap-{run}-',n+{offset}),'PORTAL_USER','PORTAL_USER','[]',TRUE FROM e2_numbers;
      INSERT INTO fg_promo_purchase_intent(promotion_id,principal_id,application_id,api_id,sku_id,
        period_yyyymm,client_request_id,request_fingerprint,activity_epoch,sku_revision,quota_units,
        price_cents,effective_at,expires_at,creation_deadline_at,status)
      SELECT p.id,actor.id,{app},p.api_id,p.sku_id,p.period_yyyymm,CONCAT('e2-cap-',actor.id),
        SHA2(actor.username,256),p.epoch,p.sku_revision,p.quota_units,p.promo_price_cents,
        p.begins_at,p.ends_at+INTERVAL 1 HOUR,p.begins_at,'EXPIRED'
      FROM fg_promotion p JOIN e2_numbers
      JOIN fg_principal actor ON actor.username=CONCAT('e2-cap-{run}-',n+{offset}) WHERE p.id={activity};
      INSERT INTO fg_promo_outbox(event_id,intent_id,payload_json,status)
      SELECT CONCAT('e2000002-0000-4000-8000-',LOWER(LPAD(HEX(i.id),12,'0'))),i.id,
        JSON_OBJECT('eventVersion',1,'eventId',CONCAT('e2000002-0000-4000-8000-',LOWER(LPAD(HEX(i.id),12,'0'))),
         'intentId',i.id,'promotionId',i.promotion_id,'activityEpoch',i.activity_epoch,'occurredAtUtc','2026-11-29T00:00:00Z'),
        'SENT' FROM fg_promo_purchase_intent i JOIN e2_numbers
        JOIN fg_principal actor ON actor.username=CONCAT('e2-cap-{run}-',n+{offset})
         AND actor.id=i.principal_id WHERE i.promotion_id={activity}
    """,True)
capacity, elapsed = report(f'/admin/promotions/{activity}/reconciliation')
assert capacity['checked']==args.capacity and capacity['integrityGaps']==0,capacity
plan = lab.sql(f"""EXPLAIN SELECT id FROM fg_promo_purchase_intent WHERE promotion_id={activity}
                   AND id>0 ORDER BY id LIMIT 256""")
old = lab.request('/admin/messaging/events?chain=promotion&limit=1',lab.admin)[0]
found = lab.request('/admin/messaging/events?chain=promotion&eventId='+old['event_id'],lab.admin)
assert len(found)==1 and found[0]['id']==old['id']
login_digest = hashlib.sha256(('account:'+lab.browser['adminLogin'].lower()).encode()).hexdigest()
key = 'fg:auth:admin-limit:'+login_digest
lab.redis('SET',key,'60','EX','60')
try:
    lab.request('/admin/auth/login',body={'username':lab.browser['adminLogin'],'password':lab.browser['password']},expected=429)
finally:
    lab.redis('DEL',key)

lab.save('v12-e2-boundaries.json',{'exitCode':0,'commerce':commerce_results,'usage':usage_results,
    'orphansDetected':broken['integrityGaps'],'utcAdjacentEvents':next_day['checked'],
    'capacity':capacity['checked'],'capacityHttpSeconds':elapsed,'usageExplain':event_plan,
    'promotionExplain':plan,'historicalLookup':True,'loginRateLimit429':True})
print('E2_BOUNDARIES_PASS',flush=True)
