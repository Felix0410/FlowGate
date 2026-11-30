#!/usr/bin/env python3
"""验证批次公平、恢复及单条过期事务隔离，仅运行于显式选中的随机 owner。"""
import argparse
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from v12_d_lab import Lab,c

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner',required=True)
args = parser.parse_args()
lab = Lab()
if args.owner!=lab.state['owner'] or lab.state['project']!='flowgate-v11-demo-'+args.owner[:12]:
    raise SystemExit('指定 owner 不属于此隔离候选')
broker = lab.container('rabbitmq')
lab.container('mysql')
lab.container('redis')

# 1. 不删除先前活动。新增的前 20 个在 Redis 恢复过程中一直保持活跃。
activities = [lab.promotion('E2 fairness '+str(i),1)['id'] for i in range(21)]
tail = activities[-1]
previous = lab.request(f'/admin/promotions/{tail}',lab.admin)['epoch']
lab.redis('DEL',*(f'fg:c:promo:gate:{tail}:{key}' for key in ('epoch','state','remaining')))
began = time.monotonic()
lab.wait(lambda:lab.redis('GET',f'fg:c:promo:gate:{tail}:state')=='READY','后排活动 Redis 自动恢复',125)
recover = round(time.monotonic()-began,2)
assert lab.request(f'/admin/promotions/{tail}',lab.admin)['epoch']>previous
front = ','.join(map(str,activities[:20]))
assert lab.sql(f"SELECT COUNT(*) FROM fg_promotion WHERE id IN ({front}) AND status IN ('READY','RUNNING')")=='20'

# 2. 双 Control 同时竞争单个名额，使用两个独立 Portal 用户及应用。
login = 'e2-'+secrets.token_hex(6)
password = secrets.token_urlsafe(24)
lab.request('/portal/api/auth/register',body={'loginName':login,'password':password,'displayName':'E2竞争'},expected=201)
tokens = [lab.portal(),lab.request('/portal/api/auth/login',body={'loginName':login,'password':password})['token']]
apps = [lab.app(token)['id'] for token in tokens]
def claim(pair):
    index, token = pair
    return c.http_json([lab.base,lab.second][index],f'/portal/api/promotions/{tail}/claim',token,
        {'applicationId':apps[index],'clientRequestId':secrets.token_hex(12)})[0]
with ThreadPoolExecutor(max_workers=2) as pool:
    statuses = sorted(pool.map(claim,enumerate(tokens)))
assert statuses==[202,409],statuses
assert lab.sql(f'SELECT reserved,sold FROM fg_promo_stock WHERE promotion_id={tail}')=='1\t0'

# 3. 同时放入两个来自正常受理的 Intent，故意使第一条 Slot 无效。数据库必须回滚整个失败事务。
broken, normal = [lab.promotion('E2 expiry '+str(i),1,creation=300)['id'] for i in range(2)]
expiry_apps = [lab.app(tokens[0])['id'] for _ in range(2)]
c.command(['docker','stop','-t','5',broker],timeout=20)
try:
    ids = []
    for promotion, app_id in zip((broken,normal),expiry_apps):
        row = lab.request(f'/portal/api/promotions/{promotion}/claim',tokens[0],
            {'applicationId':app_id,'clientRequestId':secrets.token_hex(12)},202)
        ids.append(row['intentId'])
    lab.sql(f"""UPDATE fg_api_entitlement_slot SET holder_id=holder_id+10000000 WHERE application_id={expiry_apps[0]};
              UPDATE fg_promo_purchase_intent SET creation_deadline_at=UTC_TIMESTAMP(3)-INTERVAL 1 MINUTE WHERE id IN ({ids[0]},{ids[1]})""",True)
    lab.wait(lambda:lab.sql(f'SELECT status FROM fg_promo_purchase_intent WHERE id={ids[1]}')=='EXPIRED',
             '正常记录隔离释放',25)
    assert lab.sql(f'SELECT status FROM fg_promo_purchase_intent WHERE id={ids[0]}')=='ACCEPTED'
    assert lab.sql(f'SELECT reserved FROM fg_promo_stock WHERE promotion_id={broken}')=='1'
    assert lab.sql(f'SELECT state FROM fg_api_entitlement_slot WHERE application_id={expiry_apps[1]}')=='AVAILABLE'
    lab.sql(f'UPDATE fg_api_entitlement_slot SET holder_id={ids[0]} WHERE application_id={expiry_apps[0]}', True)
    lab.wait(lambda:lab.sql(f'SELECT status FROM fg_promo_purchase_intent WHERE id={ids[0]}')=='EXPIRED',
             '修正测试记录后自动重检',25)
finally:
    c.command(['docker','start',broker])
lab.wait(lambda:c.rabbit_probe(lab.env,lab.state['project'],args.owner),'Rabbit 恢复',60)
began = time.monotonic()
lab.sql(f'UPDATE fg_promotion SET ends_at=UTC_TIMESTAMP(3)-INTERVAL 1 SECOND WHERE id={tail}',True)
lab.wait(lambda:lab.sql(f'SELECT status FROM fg_promotion WHERE id={tail}')=='ENDED',
         '后排活动自动结束',125)
end_seconds=round(time.monotonic()-began,2)
lab.save('v12-e2-maintenance.json',{'exitCode':0,'activities':len(activities),'scheduleDelaySeconds':30,
    'restoreSeconds':recover,'endSeconds':end_seconds,'statusCompetition':statuses,
    'expiryIsolated':True,'brokenIntentRetriedAfterRepair':True})
print('E2_MAINTENANCE_PASS',flush=True)
