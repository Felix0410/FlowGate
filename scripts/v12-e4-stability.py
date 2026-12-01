#!/usr/bin/env python3
"""Owner-pinned E4: mixed traffic, online publish/rollback, accounting and V12 contention."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import gzip
import json
import secrets
import subprocess
import time

from v12_d_lab import Lab, c
from v12_e4_arrival import run

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner', required=True)
parser.add_argument('--seconds', type=int, default=300)
parser.add_argument('--rate', type=int, default=120)
args = parser.parse_args()
lab = Lab(authenticate=False)
assert lab.state['owner'] == args.owner and lab.state['project'] != 'flowgate-local'
lab.admin = lab.login()
fixture = json.loads((lab.work / 'e4-bench.json').read_text())
assert fixture['owner'] == args.owner
gateways = fixture['gateways']
caller = fixture['caller']
user = lab.portal()
routes = {(group, kind): row for group, kind, row in fixture['routes']}
out = c.ROOT / 'docs/acceptance/evidence'
tag = 'e4-' + secrets.token_hex(4)


def count(query):
    return int(lab.sql(query))


def usage():
    data = {}
    for kind, tables in {
        'V11': ('fg_quota_ledger', 'fg_outbox_event', 'fg_consumed_event', 'fg_usage_daily'),
        'V12': ('fg_api_quota_ledger', 'fg_api_usage_outbox', 'fg_api_consumed_event', 'fg_api_usage_daily'),
    }.items():
        data[kind] = [count(f'SELECT COUNT(*) FROM {table}') for table in tables[:3]]
        data[kind].append(count(f'SELECT COALESCE(SUM(grant_count),0) FROM {tables[3]}'))
    return data


def publish(rollback=None):
    now = lab.request('/admin/releases/current', lab.admin)
    path = '/admin/releases/publish' if rollback is None else f'/admin/releases/{rollback}/rollback'
    st = time.monotonic()
    release = lab.request(path, lab.admin, {'expectedVersion': now['version']})
    lab.wait(lambda: sum(n['appliedVersion'] == release['version'] and n['freshness'] == 'ONLINE'
                         for n in lab.request('/admin/nodes', lab.admin)) == 2, 'dual applied', 45)
    return {'version': release['version'], 'elapsedSeconds': time.monotonic() - st}


def app_credential():
    app = lab.app(user, 'E4 并行 ' + tag)
    listing = lab.browser['listingId']
    sku = next(s for s in lab.request(f'/portal/api/catalog/apis/{listing}/offers')
               if s['kind'] == 'PAID_BASE' and s['period_policy'] == 'CURRENT_MONTH')
    order = lab.request('/portal/api/orders', user, {'applicationId': app['id'], 'skuId': sku['id'],
                                                     'clientRequestId': secrets.token_hex(12)}, 201)
    lab.request('/portal/api/orders/' + order['orderNo'] + '/simulate-pay', user, {})
    lab.wait(lambda: lab.request('/portal/api/orders/' + order['orderNo'], user)['status'] == 'FULFILLED',
             'five-unit fixture purchase')
    return app['id'], lab.request(f"/portal/api/apps/{app['id']}/credentials/issue", user, {})['token']


def contention(mode, credentials):
    before = usage()
    per_app = {}
    # 1. 保持路由、100 请求、到达率和并发一致，仅改变参与竞争的应用数量。
    def target(n):
        credential = credentials[n % len(credentials)][1]
        return gateways[(n // len(credentials)) % 2] + '/api/v12/fast/1', credential

    rows, result = run(target, 200, 100, 64)
    for app, _ in credentials:
        per_app[app] = lab.sql(f'SELECT remaining_units FROM fg_api_quota_balance WHERE application_id={app}')
    expected = 5 * len(credentials)
    assert result['counts'] == {'200':expected,'429:QUOTA_EXHAUSTED':100-expected}, result
    assert set(per_app.values()) == {'0'}, per_app
    lab.wait(lambda: usage()['V12'][2] == before['V12'][2]+expected,'V12 usage consumed',90)
    assert [a-b for a,b in zip(usage()['V12'],before['V12'])] == [expected]*4
    return rows, dict(result, expectedBusinessRejections=100-expected, unexpectedErrors=0,
                      mode=mode, remainingByApp=per_app)


def app_cache_miss():
    route = routes['METERED_V12', 'fast']['path']
    absent = 'fgapp_' + secrets.token_urlsafe(32)
    before = usage()
    redis_before = lab.redis('INFO','commandstats')
    rows, result = run(lambda n:(gateways[n%2]+route,absent),120,600,32)
    assert result['counts']=={'401:INVALID_CALLER':600},result
    assert all(usage()[kind][:2]==before[kind][:2] for kind in before)
    return rows,dict(result,expectedBusinessRejections=600,unexpectedErrors=0,
                     redisBefore=redis_before,redisAfter=lab.redis('INFO','commandstats'))


def settled():
    return all(len(set(counts))==1 for counts in usage().values())


lab.wait(settled,'original usage settles before measured trials',600)
cache_miss = app_cache_miss()
print('APP cache miss',cache_miss[1]['counts'],flush=True)
hot = contention('single-hot-app', [app_credential()])
many = contention('eight-parallel-apps', [app_credential() for _ in range(8)])
print('CONTENTION',hot[1]['counts'],many[1]['counts'],flush=True)
groups = ('PROXY', 'GOVERNED', 'METERED_V11', 'METERED_V12')
keys = (None, caller, fixture['v11'], fixture['v12'])
base_version = lab.request('/admin/releases/current', lab.admin)['version']
service = lab.request('/admin/services', lab.admin)[0]
path = '/api/' + tag + '/publish'
api = lab.request('/admin/apis', lab.admin, {'serviceId':service['id'], 'method':'GET', 'publicPath':path,
                  'upstreamPath':'/demo/fast/e4', 'isPublic':True, 'requiredScope':'', 'enabled':True}, 201)
route = lab.request('/admin/routes', lab.admin, {'apiId':api['id'],'routeId':tag,'priority':0,'enabled':True},201)
p = lab.request('/admin/policies', lab.admin, {'code':tag,'type':'RATE_LIMIT','scope':'ROUTE',
                'parametersJson':'{"capacity":4,"refillPerSecond":1}','enabled':True},201)
lab.request(f"/admin/policies/{p['id']}/bindings",lab.admin,{'targetType':'ROUTE','targetId':route['id']},201)


def mixed_target(n):
    i = n % 4
    return gateways[(n//4)%2]+routes[groups[i],'fast']['path'], keys[i]


def resources():
    pids = [process['pid'] for process in lab.state['processes'].values()]
    pids.extend([lab.cleanup['secondControlPid'],lab.cleanup['secondPid']])
    return {'ps':subprocess.check_output(['ps','-p',','.join(map(str,pids)),
                                         '-o','pid=,time=,rss='],text=True),
            'mysql':lab.sql("SHOW GLOBAL STATUS WHERE Variable_name IN ('Questions','Threads_running','Innodb_row_lock_waits','Innodb_row_lock_time')"),
            'redis':lab.redis('INFO','stats')}


def roll_during_load():
    time.sleep(3)
    released = publish()
    # 2. 两个 Gateway 同时争用同一 Redis Lua Key，共享容量而非每节点各 4 次。
    rows, limited = run(lambda n:(gateways[n%2]+path,None),400,24,16)
    elapsed = limited['elapsedSeconds']
    assert elapsed < 1 and limited['counts'] == {'200':4,'429:RATE_LIMITED':20}, limited
    restored = publish(base_version)
    print('PUBLISH_ROLLBACK',released,restored,limited['counts'],flush=True)
    for gateway in gateways:
        lab.request(path,expected=404,base=gateway)
    return released,restored,limited,rows


before = usage()
before_resources = resources()
with ThreadPoolExecutor(max_workers=1) as executor:
    future = executor.submit(roll_during_load)
    mixed_raw, mixed = run(mixed_target,args.rate,args.rate*args.seconds,96)
    release,rollback,limited,limited_raw = future.result()
after_resources = resources()
assert mixed['counts'] == {'200':args.rate*args.seconds},mixed
# 3. 逐链检查 ledger、outbox、Consumed 和日报同增量，失配保留证据。
intended = {kind:sum(r[1]==200 and groups[r[0]%4]=='METERED_'+kind for r in mixed_raw) for kind in ('V11','V12')}
lab.wait(lambda: all(usage()[kind][2]==before[kind][2]+delta for kind,delta in intended.items()),
         'both usage chains settle',180)
after = usage()
assert all([a-b for a,b in zip(after[kind],before[kind])] == [delta]*4 for kind,delta in intended.items())
for table in ('fg_quota_balance','fg_api_quota_balance'):
    assert count(f'SELECT COUNT(*) FROM {table} WHERE remaining_units<0')==0
with gzip.open(out/'v12-e4-stability.csv.gz','wt') as stream:
    writer=csv.writer(stream)
    writer.writerow(['scenario','sequence','status','businessCode','latencyMs','bytes','sendSeconds','doneSeconds','dispatchLagMs'])
    for name, values in [('app-cache-miss',cache_miss[0]),('hot',hot[0]),('many',many[0]),('rate-limit',limited_raw),('mixed',mixed_raw)]:
        writer.writerows((name,*row) for row in values)
report={'before':before,'after':after,'appCacheMiss':cache_miss[1],'hot':hot[1],'many':many[1],'mixed':mixed,'rateLimit':limited,
        'release':release,'rollback':rollback,'beforeResources':before_resources,'afterResources':after_resources}
(out/'v12-e4-stability.json').write_text(json.dumps(report,indent=2)+'\n')
print('E4_STABILITY_PASS',json.dumps({k:report[k] for k in ('hot','many','mixed','rateLimit','release','rollback')}),flush=True)
