#!/usr/bin/env python3
"""Fail closed and restore only the identified E4 runtime nodes."""
import argparse
import json
import os
import signal
import subprocess
import sys
import time

from v12_d_lab import Lab, c, r

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner', required=True)
args = parser.parse_args()
lab = Lab(authenticate=False)
assert lab.state['owner'] == args.owner and lab.state['project'] != 'flowgate-local'
fixture = json.loads((lab.work / 'e4-bench.json').read_text())
assert fixture['owner'] == args.owner
gateways = fixture['gateways']
routes = {(group, kind): row for group, kind, row in fixture['routes']}
proxy = routes['PROXY','fast']['path']
metered = routes['METERED_V12','fast']['path']
token = fixture['v12']
results = {}

# 1. Redis 确权失败时停止计量转发，公开代理可独立工作。
redis = lab.container('redis')
before = lab.sql('SELECT COUNT(*) FROM fg_api_quota_ledger')
c.command(['docker','pause',redis])
try:
    start = time.monotonic()
    lab.request(metered,token,expected=503,base=gateways[0])
    lab.request(proxy,base=gateways[1])
    assert lab.sql('SELECT COUNT(*) FROM fg_api_quota_ledger')==before
    results['redis']={'metered':503,'public':200,'durationSeconds':time.monotonic()-start,'uncharged':True}
finally:
    c.command(['docker','unpause',redis])
lab.wait(lambda:c.http_json(lab.base,'/status')[1].get('redis')=='UP','redis ready')

# 2. Control 1 停止后，网关保留上一可信配置；配额控制 RPC 拒绝，Control 2 仍提供管理。
control = r.owned_pid(lab.home,lab.state,'flowgate-control')
assert control
os.kill(control,signal.SIGTERM)
try:
    r.wait_for(lambda:r.identity(control) is None,'owned control1 exit',30)
    start = time.monotonic()
    lab.request('/status',base=lab.second)
    lab.request(metered,token,expected=503,base=gateways[0])
    lab.request(proxy,base=gateways[1])
    assert lab.sql('SELECT COUNT(*) FROM fg_api_quota_ledger')==before
    results['control']={'metered':503,'public':200,'secondControl':200,
                        'durationSeconds':time.monotonic()-start,'uncharged':True}
finally:
    subprocess.run([sys.executable,'-B',str(c.ROOT/'scripts/v12-d-preview.py'),'start'],check=True)
lab = Lab()

# 3. Gateway 2 停止，Gateway 1 继续转发，持久化事实不需要修补即可恢复双节点。
pid = lab.cleanup['secondPid']
identity = r.identity(pid)
assert identity and str(lab.home/'artifacts/flowgate-gateway.jar') in identity[0]
assert '-Dflowgate.v12-test.owner='+args.owner in identity[0] or '-Dflowgate.v11-demo.owner='+args.owner in identity[0]
os.kill(pid,signal.SIGTERM)
try:
    r.wait_for(lambda:r.identity(pid) is None,'owned second gateway exit',30)
    assert r.port_free(lab.baseline['ports']['gateway2'])
    lab.request(proxy,base=gateways[0])
    results['gateway']={'primaryPublic':200,'secondPortClosed':True}
finally:
    subprocess.run([sys.executable,'-B',str(c.ROOT/'scripts/v12-d-preview.py'),'start'],check=True)
for gateway in gateways:
    lab.request(metered,token,base=gateway)
after = lab.sql('SELECT COUNT(*) FROM fg_api_quota_ledger')
assert int(after)==int(before)+2
results['restoredMeteredLedgerDelta']=2
(c.ROOT/'docs/acceptance/evidence/v12-e4-node-recovery.json').write_text(json.dumps(results,indent=2)+'\n')
print('E4_NODE_RECOVERY_PASS',results,flush=True)
