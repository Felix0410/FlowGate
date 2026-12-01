#!/usr/bin/env python3
"""Observe existing authoritative V11/V12 backlogs without injecting traffic."""
import argparse
import json
import time

from v12_d_lab import Lab, c

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--owner', required=True)
parser.add_argument('--phase', choices=['before', 'after'], required=True)
args = parser.parse_args()
lab = Lab(authenticate=False)
assert lab.state['owner'] == args.owner and lab.state['project'] != 'flowgate-local'
started = time.monotonic()
samples = []
for index in range(11):
    row = lab.sql("""
        SELECT 'V11',(SELECT COUNT(*) FROM fg_outbox_event),
               (SELECT COUNT(*) FROM fg_outbox_event WHERE status='SENT'),
               (SELECT COUNT(*) FROM fg_consumed_event)
        UNION ALL
        SELECT 'V12',(SELECT COUNT(*) FROM fg_api_usage_outbox),
               (SELECT COUNT(*) FROM fg_api_usage_outbox WHERE status='SENT'),
               (SELECT COUNT(*) FROM fg_api_consumed_event)
        """)
    counts = {name:list(map(int, rest)) for name,*rest in (line.split('\t') for line in row.splitlines())}
    samples.append({'seconds':time.monotonic()-started,'outboxSentConsumed':counts})
    if index!=10:
        time.sleep(1)
first, last = samples[0], samples[-1]
elapsed = last['seconds']-first['seconds']
assert all(first['outboxSentConsumed'][kind][0]==last['outboxSentConsumed'][kind][0] for kind in ('V11','V12'))
rates = {kind:{'publishedPerSecond':(last['outboxSentConsumed'][kind][1]-first['outboxSentConsumed'][kind][1])/elapsed,
               'consumedPerSecond':(last['outboxSentConsumed'][kind][2]-first['outboxSentConsumed'][kind][2])/elapsed}
         for kind in ('V11','V12')}
sha = c.file_hash(lab.home/'artifacts/flowgate-control.jar')
report = {'phase':args.phase,'controlJarSha256':sha,'samples':samples,'rates':rates}
(c.ROOT/'docs/acceptance/evidence'/f'v12-e4-drain-{args.phase}.json').write_text(json.dumps(report,indent=2)+'\n')
print('E4_DRAIN_SAMPLE',json.dumps(report),flush=True)
