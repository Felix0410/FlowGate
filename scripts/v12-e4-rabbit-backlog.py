#!/usr/bin/env python3
"""Recover four real application backlogs on the explicit E4 owner."""
import argparse
import json
import hashlib
import re
import secrets
import time

from v12_d_lab import Lab, c
from v12_e4_arrival import run

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner', required=True)
args = parser.parse_args()
lab = Lab(authenticate=False)
assert lab.state['owner'] == args.owner and lab.state['project'] != 'flowgate-local'
lab.admin = lab.login()
fixture = json.loads((lab.work / 'e4-bench.json').read_text())
assert fixture['owner'] == args.owner
gateways = fixture['gateways']
routes = {(group, kind): row for group, kind, row in fixture['routes']}
broker = lab.container('rabbitmq')
user = lab.portal()
tag = secrets.token_hex(5)
checks = {
    'legacy': ('fg_outbox_event', 'fg_consumed_event', 200),
    'api': ('fg_api_usage_outbox', 'fg_api_consumed_event', 200),
    'commerce': ('fg_business_outbox', 'fg_business_event_consumed', 12),
    'promotion': ('fg_promo_outbox', 'fg_promo_event_consumed', 8),
}


def state():
    # 一次查询采样四条真实链路的新增事件、SENT 和幂等消费事实。
    sql = ' UNION ALL '.join(
        f"SELECT '{name}',COUNT(*),COALESCE(SUM(o.status='SENT'),0),COUNT(c.event_id) "
        f"FROM {outbox} o LEFT JOIN {consumed} c ON c.event_id=o.event_id WHERE o.id>{max_ids[name]}"
        for name,(outbox,consumed,_) in checks.items())
    return {name:list(map(int, values)) for name,*values in
            (row.split('\t') for row in lab.sql(sql).splitlines())}


def credential(mode):
    original = fixture[mode.lower()]
    digest = hashlib.sha256(original.encode()).hexdigest()
    if lab.redis('EXISTS','fg:auth:app:'+digest)=='1':
        return original
    # 既有恢复脚本可能清空本轮 Redis，轮换真凭证供后续故障复验。
    route_id = routes['METERED_'+mode,'fast']['routeId']
    if not re.fullmatch(r'[a-zA-Z0-9_-]+',route_id):
        raise ValueError('invalid fixture route')
    table = 'fg_quota_ledger' if mode=='V11' else 'fg_api_quota_ledger'
    app = int(lab.sql(f"SELECT application_id FROM {table} WHERE route_id='{route_id}' ORDER BY id LIMIT 1"))
    if mode=='V11':
        return lab.request(f'/admin/apps/{app}/credentials/rotate',lab.admin,{'scopes':['demo:read']})['token']
    return lab.request(f'/portal/api/apps/{app}/credentials/rotate',user,{})['token']


def settled():
    for name in ('legacy', 'api'):
        outbox, _, _ = checks[name]
        if lab.sql(f"SELECT COUNT(*) FROM {outbox} WHERE status IN ('NEW','IN_FLIGHT','FAILED')")!='0':
            return False
    return True


def make_order():
    app = lab.app(user, 'E4 backlog ' + tag)
    return lab.request('/portal/api/orders', user, {'applicationId':app['id'], 'skuId':paid['id'],
                      'clientRequestId':secrets.token_hex(12)},201)['orderNo']


# 清空前次试验的自然积压，恢复计时只覆盖本轮新建队列。
lab.wait(settled,'previous outboxes settle before fault injection',600)
app_tokens = {mode:credential(mode) for mode in ('V11','V12')}
offers = lab.request(f"/portal/api/catalog/apis/{lab.browser['listingId']}/offers")
paid = next(s for s in offers if s['kind']=='PAID_BASE' and s['period_policy']=='CURRENT_MONTH')
orders = [make_order() for _ in range(12)]
promotion = lab.promotion('E4 四链积压 '+tag,checks['promotion'][2])
competitors = []
for i in range(checks['promotion'][2]):
    username = 'e4-backlog-'+tag+'-'+str(i)
    login = {'loginName':username,'password':lab.browser['password']}
    lab.request('/portal/api/auth/register',body={**login,'displayName':username},expected=201)
    token = lab.request('/portal/api/auth/login',body=login)['token']
    competitors.append((token,lab.app(token)['id']))
max_ids = {name:int(lab.sql(f'SELECT COALESCE(MAX(id),0) FROM {outbox}'))
           for name,(outbox,_,_) in checks.items()}
expected = {name:count for name,(_,_,count) in checks.items()}
traffic = {}
intents = []
c.command(['docker','stop','-t','3',broker], timeout=20)
try:
    for name in ('V11','V12'):
        route = routes['METERED_'+name,'fast']['path']
        _, report = run(lambda n:(gateways[n%2]+route,app_tokens[name]),40,200,64)
        assert report['counts']=={'200':200},report
        traffic[name]=report
    for i, order in enumerate(orders):
        lab.request('/portal/api/orders/'+order+'/simulate-pay',user,{},
                    base=(lab.base,lab.second)[i%2])
    for i, (token, app) in enumerate(competitors):
        value = lab.request(f"/portal/api/promotions/{promotion['id']}/claim",token,
                            {'applicationId':app,'clientRequestId':secrets.token_hex(12)},202,
                            base=(lab.base,lab.second)[i%2])
        intents.append(value['intentId'])
    queued = state()
    assert queued == {key:[count,0,0] for key,count in expected.items()},queued
finally:
    restarted = time.monotonic()
    c.command(['docker','start',broker], timeout=25)
    lab.wait(lambda: c.rabbit_probe(lab.env,lab.state['project'],args.owner),'Rabbit connectivity restored',60)

samples = []
first = {}
published = {}
done = {}
while time.monotonic()-restarted < 150:
    now = time.monotonic()-restarted
    observed = state()
    samples.append({'afterRestartSeconds':now,'createdSentConsumed':observed})
    for name,count in expected.items():
        if observed[name][1] or observed[name][2]:
            first.setdefault(name,now)
        if observed[name][1]==count:
            published.setdefault(name,now)
        if observed[name]==[count,count,count]:
            done.setdefault(name,now)
    if len(done)==len(expected):
        break
    time.sleep(.25)
out = c.ROOT/'docs/acceptance/evidence/v12-e4-rabbit-backlog.json'
partial = {'pausedBrokerCounts':queued,'expected':expected,'usageRequestMetrics':traffic,'samples':samples,
           'observedDrainedAfterRestartSeconds':done}
out.write_text(json.dumps(partial,indent=2)+'\n')
assert len(done)==len(expected),samples[-1]
for order in orders:
    assert lab.request('/portal/api/orders/'+order,user)['status']=='FULFILLED'
activity = lab.request('/admin/promotions/'+str(promotion['id'])+'/reconciliation',lab.admin)
assert activity['integrityGaps']==0 and activity['reserved']==expected['promotion'] and activity['sold']==0,activity
order_count = lab.sql(f"SELECT COUNT(DISTINCT order_id) FROM fg_promo_purchase_intent WHERE promotion_id={promotion['id']}")
assert int(order_count)==expected['promotion'],order_count
# 用采样完成后时刻作为观察上界，速率包含 Broker 初始化、重连、Outbox 及消费。
report = {**partial,
          'observedFirstProgressAfterRestartSeconds':first,'observedPublishedAfterRestartSeconds':published,'observedDrainedAfterRestartSeconds':done,
          'effectivePublishPerSecondIncludingRecovery':{name:expected[name]/elapsed for name,elapsed in published.items()},
          'effectiveConsumePerSecondIncludingRecovery':{name:expected[name]/elapsed for name,elapsed in done.items()},
          'paymentsFulfilled':len(orders),'distinctPromotionIntents':len(set(intents)),
          'distinctPromotionOrders':int(order_count),'promotionReconciliation':activity}
out.write_text(json.dumps(report,indent=2)+'\n')
print('E4_RABBIT_BACKLOG_PASS',queued,done,flush=True)
