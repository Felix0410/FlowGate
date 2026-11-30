#!/usr/bin/env python3
"""E2 random-owner lease test. Run only after --init in an isolated temporary workspace."""
import argparse
import json
import os
import secrets
import subprocess
from concurrent.futures import ThreadPoolExecutor
from v12_d_lab import Lab, c

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner', required=True)
parser.add_argument('--verify-replay', action='store_true')
args = parser.parse_args()
lab = Lab()
owner = lab.state['owner']
if args.owner != owner or lab.state['project'] != 'flowgate-v11-demo-' + owner[:12]:
    raise SystemExit('指定 owner 不属于此隔离候选')
lab.container('mysql')
broker = lab.container('rabbitmq')
classpath = lab.libs()
env = dict(os.environ, **lab.env)
probe = [lab.java, '-cp', classpath, str(c.ROOT/'scripts/V12E2PromotionLeaseProbe.java')]
if args.verify_replay:
    cases = json.loads((c.ROOT/'docs/progress/evidence/v12-e2-promotion-lease.json').read_text())['cases']
    pending, confirmed = cases[1], cases[2]
    event = pending['eventId']
    intent = pending['intent']
    promotion = lab.sql(f'SELECT promotion_id FROM fg_promo_purchase_intent WHERE id={intent}')

    def candidate():
        values = lab.request(f'/admin/promotions/{promotion}/events',lab.admin)
        return next((row for row in values if row['event_id']==event and row['can_replay']),None)

    lab.wait(candidate,'节点和事件真实 300 秒冷却',365)
    confirmed_promotion = lab.sql(f"SELECT promotion_id FROM fg_promo_purchase_intent WHERE id={confirmed['intent']}")
    observed = lab.request(f'/admin/promotions/{confirmed_promotion}/events',lab.admin)[0]
    assert observed['consumed_at'] and not observed['can_replay']
    lab.request('/admin/promotions/events/'+confirmed['eventId']+'/replay',lab.admin,{},409)
    # 两个 ADMIN 请求竞争同一原事件，真正过期的 Intent 仍只能记终态。
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = sorted(pool.map(lambda base:c.http_json(base,'/admin/promotions/events/'+event+'/replay',
                                                        lab.admin,{})[0],(lab.base,lab.second)))
    assert states==[200,409],states
    lab.wait(lambda:lab.sql(f"SELECT result FROM fg_promo_event_consumed WHERE intent_id={intent}")=='IGNORED_TERMINAL',
             '过期意图只消费终态',60)
    assert lab.sql(f"SELECT COUNT(*) FROM fg_audit_log WHERE action='REPLAY_PROMO_EVENT' AND target_id='{event}'")=='1'
    config = '\n'.join(lab.env[k] for k in ('FLOWGATE_RABBITMQ_HOST','FLOWGATE_RABBITMQ_PORT',
                                            'FLOWGATE_RABBITMQ_USERNAME','FLOWGATE_RABBITMQ_PASSWORD'))+'\n'
    for case in (pending,confirmed):
        payload = lab.sql(f"SELECT payload_json FROM fg_promo_outbox WHERE id={case['id']}")
        c.command([lab.java,'-cp',classpath,str(c.ROOT/'scripts/V12RabbitPublishProbe.java'),
                   'flowgate.commerce.v12','promo-intent'],data=config+(payload+'\n')*2,timeout=20)
    lab.wait(lambda: lab.request('/admin/messaging/diagnostics',lab.admin)['chains'][-1]['broker'].get('ready')==0,
             '重复消息队列排空',30)
    assert lab.sql(f'SELECT COUNT(*) FROM fg_order WHERE promo_intent_id={intent}')=='0'
    assert lab.sql(f'SELECT reserved,sold FROM fg_promo_stock WHERE promotion_id={promotion}')=='0\t0'
    assert lab.sql(f"SELECT COUNT(*) FROM fg_order WHERE promo_intent_id={confirmed['intent']}")=='1'
    assert lab.sql(f'SELECT COUNT(*) FROM fg_promo_event_consumed WHERE intent_id={intent}')=='1'
    lab.save('v12-e2-promotion-replay.json',{'exitCode':0,'eventId':event,'adminStatuses':states,
             'consumedDenied':True,'terminal':'IGNORED_TERMINAL','expiredOrders':0,'replayedAuditRows':1})
    print('E2_PROMOTION_REPLAY_PASS',flush=True)
    raise SystemExit(0)

app = lab.app(lab.portal())['id']
token = lab.portal()
activities = [lab.promotion('E2 租约 '+str(i), 1) for i in range(3)]
# 每个活动使用独立应用，避免同 API/月的 BASE Slot 互斥干扰测试。
apps = [app] + [lab.app(token)['id'] for _ in range(2)]
intents = []
c.command(['docker','stop','-t','5',broker], timeout=20)
try:
    for activity, app_id in zip(activities, apps):
        intent = lab.request(f'/portal/api/promotions/{activity["id"]}/claim', token,
                             {'applicationId':app_id,'clientRequestId':secrets.token_hex(12)},202)
        intents.append(int(intent['intentId']))
    lab.stop_controls()
finally:
    c.command(['docker','start',broker])
lab.wait(lambda:c.rabbit_probe(lab.env,lab.state['project'],owner), 'Rabbit 恢复', 60)
result = []
ids = ','.join(map(str,intents))
lab.sql(f"""UPDATE fg_promo_outbox SET status='FAILED', lease_owner=NULL, lease_until=NULL,
              next_attempt_at=UTC_TIMESTAMP(3)+INTERVAL 1 HOUR WHERE intent_id IN ({ids})""",True)
for i, (intent, count, mode) in enumerate(zip(intents,(6,7,7),('crash','crash','confirm'))):
    row_id = int(lab.sql(f'SELECT id FROM fg_promo_outbox WHERE intent_id={intent}'))
    lab.sql(f"""UPDATE fg_promo_outbox SET status='NEW',attempt_count={count},
                next_attempt_at=UTC_TIMESTAMP(3) WHERE id={row_id}""",True)
    run = subprocess.run(probe+[mode,str(row_id)], env=env, text=True, capture_output=True, timeout=20)
    boundary = 'CONFIRM_BEFORE_WRITEBACK' if mode=='confirm' else 'LEASE_BEFORE_PUBLISH'
    assert run.returncode==27 and boundary in run.stdout,(mode,run.returncode)
    status,attempt,lease = lab.sql(f'SELECT status,attempt_count,lease_owner FROM fg_promo_outbox WHERE id={row_id}').split('\t')
    assert status=='IN_FLIGHT' and int(attempt)==count+1
    event = lab.sql(f'SELECT event_id FROM fg_promo_outbox WHERE id={row_id}')
    result.append({'id':row_id,'intent':intent,'eventId':event,'attempt':int(attempt),
                   'boundary':boundary,'processExit':run.returncode,'oldOwner':lease})
# 第七次自然到期可重领。两个 Control 同时跑收敛，被 Confirm 的消息交由真正消费者。
lab.restart(cache=True,promo=True)
lab.wait(lambda:lab.sql(f"SELECT COUNT(*) FROM fg_promo_outbox WHERE intent_id IN ({ids}) "
                        "AND (status='SENT' OR last_error_code='FINAL_LEASE_EXPIRED')")=='3',
         '真实租约到期与双 Worker 收敛',80)
lab.wait(lambda:lab.sql(f"SELECT COUNT(*) FROM fg_promo_event_consumed WHERE intent_id IN ({intents[0]},{intents[2]})")=='2',
         '重领和 Confirm 消费',60)
with ThreadPoolExecutor(max_workers=3) as pool:
    late = list(pool.map(lambda r: subprocess.run(probe+['late',str(r['id']),r['oldOwner']],
                env=env,capture_output=True,timeout=20).returncode,result))
assert late==[0,0,0],late
state = lab.sql(f"""SELECT o.status,COALESCE(o.last_error_code,'-'),COALESCE(c.result,'-'),
                   (SELECT COUNT(*) FROM fg_order WHERE promo_intent_id=o.intent_id)
                   FROM fg_promo_outbox o LEFT JOIN fg_promo_event_consumed c ON c.event_id=o.event_id
                   WHERE o.intent_id IN ({ids}) ORDER BY o.intent_id""").splitlines()
assert state==['SENT\t-\tAPPLIED\t1','FAILED\tFINAL_LEASE_EXPIRED\t-\t0',
               'FAILED\tFINAL_LEASE_EXPIRED\tAPPLIED\t1'], state
for row in result: row.pop('oldOwner')
lab.save('v12-e2-promotion-lease.json',{'exitCode':0,'cases':result,'states':state,
         'staleWritesChecked':True,'dualControls':True,
         'pendingValidation':['300 秒冷却后的 ADMIN 补投']})
print('E2_PROMOTION_LEASE_PASS',flush=True)
