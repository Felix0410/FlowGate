#!/usr/bin/env python3
"""固定到达率/有界inflight的两轮Gateway公平对照。真实扣额，不含耗尽拒绝样本。"""
import argparse,time,secrets,json,os,concurrent.futures,threading,csv,urllib.request,urllib.error,statistics
from pathlib import Path
from datetime import datetime,timedelta,timezone
from v12_d_lab import Lab,c

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--compute', action='store_true', help='独立测量显式启用的固定CPU下游，保留原fast/slow证据')
parser.add_argument('--e4-phase', choices=['before', 'after'], help='独立 E4 对照，保留双网关和同一发布版本')
parser.add_argument('--e4-sweep', action='store_true', help='附加转发速率阶梯及短时混合稳定性')
parser.add_argument('--e4-hold-rps', type=int, choices=[2500,3500,5000], help='独占 60 秒验证指定代理档位')
parser.add_argument('--e4-capacity', action='store_true', help='只运行 15 秒代理容量阶梯，要求已准备的 E4 fixture')
parser.add_argument('--e4-tag', choices=['paired'], help='单独保留数据库热态配对结果')
parser.add_argument('--e4-profile', action='store_true', help='同一 fixture 重复 30 秒 V11/V12 矩阵，可与 JFR 配合')
args = parser.parse_args()
if (args.e4_capacity or args.e4_profile or args.e4_hold_rps) and not args.e4_phase:
 parser.error('--e4-capacity/--e4-profile requires --e4-phase')
if args.e4_sweep and not args.e4_phase:
 parser.error('--e4-sweep requires --e4-phase')
workloads = {'compute': '/demo/compute'} if args.compute else {'fast': '/demo/fast/{id}', 'slow': '/demo/slow'}
suffix = '-compute' if args.compute else ''

def request_path(path, kind):
 return path.replace('{id}', '1') + ('?delayMs=10' if kind == 'slow' else '')

l=Lab();l.wait(lambda:len([n for n in l.request('/admin/nodes',l.admin) if n.get('freshness')=='ONLINE' and 'USAGE_QUOTA_V12' in n.get('supportedFeatures',[])])==2,'trusted Gateway capabilities')
fixture_file = l.work / ('e4-bench-compute.json' if args.compute else 'e4-bench.json')
if args.e4_phase == 'after' or args.e4_capacity or args.e4_profile or args.e4_hold_rps:
 fixture = json.loads(fixture_file.read_text())
 assert fixture['owner'] == l.state['owner']
 if not args.e4_hold_rps:
  assert l.request('/admin/releases/current',l.admin)['version'] == fixture['version']
 gateways,demo,caller,v11,v12 = (fixture[key] for key in ('gateways','demo','caller','v11','v12'))
 routes = {(group,kind):row for group,kind,row in fixture['routes']}
else:
 run=secrets.token_hex(4);token=l.portal();dev=l.request('/portal/api/my-developers',token)[0];service=l.request('/admin/services',l.admin)[0];gateways=['http://127.0.0.1:'+str(l.baseline['ports'][k]) for k in ['gateway','gateway2']];demo='http://127.0.0.1:'+str(l.state['ports']['demo']);routes={};plan=l.request('/admin/plans',l.admin,{'code':'d-bench-'+secrets.token_hex(4),'name':'D性能fixture充足额度','monthlyUnits':1000000},201);legacydev=l.request('/admin/developers',l.admin,{'code':'d-bench-'+secrets.token_hex(4),'name':'D性能fixture'},201);la=l.request('/admin/apps',l.admin,{'developerId':legacydev['id'],'code':'d-bench-'+secrets.token_hex(4),'name':'D性能计量'},201);now=datetime.now(timezone.utc);first=now.replace(day=1,hour=0,minute=0,second=0,microsecond=0);end=(first+timedelta(days=32)).replace(day=1);iso=lambda x:x.isoformat(timespec='milliseconds').replace('+00:00','Z')
 l.request('/admin/subscriptions',l.admin,{'applicationId':la['id'],'planId':plan['id'],'effectiveAt':iso(first),'expiresAt':iso(end)},201);v11=l.request('/admin/apps/'+str(la['id'])+'/credentials',l.admin,{'scopes':['demo:read']})['token'];caller=l.request('/admin/callers',l.admin,{'username':'d-bench-'+secrets.token_hex(4),'scopes':['demo:read']},201)['token'];pa=l.app(token,'D性能充足额度')
 for kind,upstream in workloads.items():
  for group in ['PROXY','GOVERNED','METERED_V11','METERED_V12']:
   path='/api/d-bench/'+run+'/'+group.lower()+'/'+kind+('/{id}' if kind=='fast' else '')
   api=l.request('/admin/apis',l.admin,{'serviceId':service['id'],'method':'GET','publicPath':path,'upstreamPath':upstream,'isPublic':group=='PROXY','requiredScope':'' if group=='PROXY' else 'demo:read','enabled':True},201)
   route=l.request('/admin/routes',l.admin,{'apiId':api['id'],'routeId':'d-'+run+'-'+group.lower()+'-'+kind,'priority':0,'enabled':True},201)
   if group!='PROXY':
    for typ,params in [('RATE_LIMIT',{'capacity':10000,'refillPerSecond':10000}),('CONCURRENCY',{'maxConcurrent':64}),('CIRCUIT_BREAKER',{'failureRateThreshold':50,'slidingWindowSize':20,'minimumNumberOfCalls':10,'waitDurationMs':1000,'fallbackMode':'STATIC_JSON'})]:
     p=l.request('/admin/policies',l.admin,{'code':'d-'+secrets.token_hex(5),'type':typ,'scope':'ROUTE','parametersJson':json.dumps(params),'enabled':True},201);l.request('/admin/policies/'+str(p['id'])+'/bindings',l.admin,{'targetType':'ROUTE','targetId':route['id']},201)
   if group.startswith('METERED'):
    p=l.request('/admin/policies',l.admin,{'code':'d-'+secrets.token_hex(5),'type':'USAGE_QUOTA_V12' if group.endswith('V12') else 'USAGE_QUOTA','scope':'API','parametersJson':'{"unitsPerCall":1}','enabled':True},201);l.request('/admin/policies/'+str(p['id'])+'/bindings',l.admin,{'targetType':'API','targetId':api['id']},201)
   routes[group,kind]={'path':request_path(path, kind),'apiId':api['id'],'routeId':route['routeId'] if 'routeId' in route else 'd-'+run+'-'+group.lower()+'-'+kind}
 version=l.request('/admin/releases/current',l.admin)['version'];release=l.request('/admin/releases/publish',l.admin,{'expectedVersion':version});l.wait(lambda:sum(n['appliedVersion']==release['version'] for n in l.request('/admin/nodes',l.admin))==2,'two nodes benchmark version')
 cat=l.request('/admin/market/categories',l.admin)[0]
 for kind in workloads:
  api=routes['METERED_V12',kind]['apiId'];listing=l.request('/admin/market/listings',l.admin,{'apiId':api,'categoryId':cat['id'],'title':'D性能'+kind,'summary':'固定负载fixture，非性能承诺','docText':'D隔离性能测试'});sku=l.request('/admin/market/listings/'+str(listing['id'])+'/skus',l.admin,{'code':'d-bench-'+secrets.token_hex(4),'kind':'PAID_BASE','quotaUnits':1000000,'priceCents':990,'periodPolicy':'CURRENT_MONTH'});l.request('/admin/market/listings/'+str(listing['id'])+'/publish',l.admin,{})
  o=l.request('/portal/api/orders',token,{'applicationId':pa['id'],'skuId':sku['id'],'clientRequestId':secrets.token_hex(12)},201);l.request('/portal/api/orders/'+o['orderNo']+'/simulate-pay',token,{});l.wait(lambda:l.request('/portal/api/orders/'+o['orderNo'],token)['status']=='FULFILLED','benchmark real grant')
 v12=l.request('/portal/api/apps/'+str(pa['id'])+'/credentials/issue',token,{})['token']
 if args.e4_phase == 'before':
  from v12_d_lab import r
  r.save(fixture_file, {'owner':l.state['owner'],'version':release['version'],'gateways':gateways,'demo':demo,
                        'caller':caller,'v11':v11,'v12':v12,
                        'routes':[[group,kind,row] for (group,kind),row in routes.items()]})
# All direct/proxied calls send same X-Request-Id bytes; gateway replaces with same-length own identifier.
requestId='11111111-1111-4111-8111-111111111111';raw=[];reports=[]
def request(url,key):
 st=time.perf_counter();headers={'X-Request-Id':requestId}
 if key:headers['Authorization']='Bearer '+key
 try:
  try:response=c.HTTP.open(urllib.request.Request(url,headers=headers),timeout=5)
  except urllib.error.HTTPError as e:response=e
  with response:body=response.read();code=response.status
 except OSError:code='NETWORK_ERROR';body=b''
 return code,(time.perf_counter()-st)*1000,len(body)
def sample_resources():
 import subprocess
 pids=[l.state['processes'][x]['pid'] for x in ['flowgate-control','flowgate-gateway','flowgate-demo']]+[l.cleanup['secondControlPid'],l.cleanup['secondPid']]
 return {'ps':subprocess.check_output(['ps','-p',','.join(map(str,pids)),'-o','pid=,time=,rss='],text=True),'sql':l.sql("SHOW GLOBAL STATUS WHERE Variable_name IN ('Questions','Threads_running','Innodb_row_lock_waits','Innodb_row_lock_time');"),'rabbit':c.command(['docker','exec',l.container('rabbitmq'),'rabbitmqctl','list_queues','-p','/flowgate-v12','name','messages'],timeout=15)}
if args.e4_phase:
 from v12_e4_arrival import run as arrival
 import gzip

 keys={'DIRECT':None,'PROXY':None,'GOVERNED':caller,'METERED_V11':v11,'METERED_V12':v12}
 output=c.ROOT/'docs/acceptance/evidence'
 output.mkdir(parents=True,exist_ok=True)
 stem='v12-e4-gateway-'+args.e4_phase+suffix+('-hold-'+str(args.e4_hold_rps) if args.e4_hold_rps else '-capacity' if args.e4_capacity else '-profile' if args.e4_profile else '')+('-'+args.e4_tag if args.e4_tag else '')
 def benchmark(name, groups, rate, count, concurrency, strict):
  def target(n):
   group=groups[n%len(groups)]
   kind='compute' if args.compute else 'fast'
   if group=='DIRECT':
    return demo+request_path(workloads[kind],kind),None
   return gateways[(n//len(groups))%2]+routes[group,kind]['path'],keys[group]

  for index in range(max(160 if args.e4_tag else 24,2*len(groups))):
   url,key=target(index)
   assert request(url,key)[0]==200,(name,'warmup')
  before=sample_resources()
  started=time.time()
  rows,result=arrival(target,rate,count,concurrency)
  after=sample_resources()
  result.update(name=name,groups=groups,resourcesBefore=before,resourcesAfter=after,startEpoch=started)
  result['unexpectedErrors']=count-result['success']-result['counts'].get('CLIENT_SHED',0)
  result['expectedBusinessRejections']=0
  result['admissible']=(result['unexpectedErrors']==0 and result['sent']==count
                        and result['successLatencyMs']['p99']<=50
                        and result['actualSentRps']>=rate*.98)
  reports.append(result)
  raw.extend([name,groups[row[0]%len(groups)],*row] for row in rows)
  print(name,json.dumps({k:result[k] for k in ('successQps','counts','successLatencyMs','admissible')}),flush=True)
  if strict and result['success']!=count:
   raise AssertionError((name,result['counts']))

 try:
  if args.e4_hold_rps:
   rate=args.e4_hold_rps
   benchmark('hold-PROXY-'+str(rate),['PROXY'],rate,rate*60,128,False)
  elif args.e4_capacity:
   for rate in (2500,3500,5000,7000,9000):
    benchmark('capacity-PROXY-'+str(rate),['PROXY'],rate,rate*15,128,False)
    if not reports[-1]['admissible']:
     break
  elif args.e4_profile:
   benchmark('profile-V11-V12',['METERED_V11','METERED_V12'],110,3300,32,True)
  else:
   for repetition in range(2):
    groups=list(keys) if repetition==0 else list(reversed(keys))
    for group in groups:
     benchmark(str(repetition+1)+'-'+group,[group],100,800,32,True)
  if args.e4_sweep:
   for group in ('DIRECT','PROXY'):
    for rate in (200,400,800,1200,1800,2500):
     benchmark('sweep-'+group+'-'+str(rate),[group],rate,rate*6,96,False)
   benchmark('mixed-120s',['PROXY','GOVERNED','METERED_V11','METERED_V12'],120,14400,64,True)
 finally:
  with gzip.open(output/(stem+'.csv.gz'),'wt') as f:
   w=csv.writer(f);w.writerow(['scenario','group','sequence','status','businessCode','latencyMs','bytes','sendSeconds','doneSeconds','dispatchLagMs']);w.writerows(raw)
  (output/(stem+'.json')).write_text(json.dumps({'phase':args.e4_phase,
   'baselineSource':(c.ROOT/'source.sha').read_text().strip() if (c.ROOT/'source.sha').exists() else None,
   'controlJarSha256':c.file_hash(l.home/'artifacts/flowgate-control.jar'),
   'gatewayJarSha256':c.file_hash(l.home/'artifacts/flowgate-gateway.jar'),
   'fixtureVersion':l.request('/admin/releases/current',l.admin)['version'],
   'transport':'HTTP/1.1 keep-alive per worker and loopback origin',
   'qualifyingStage':'zero errors and shed, actual rate >=98% and successful p99 <=50ms over the scheduled stage',
   'samples':reports},indent=2)+'\n')
 raise SystemExit(0)

for round in [1,2]:
 for group in (['DIRECT','PROXY','GOVERNED','METERED_V11','METERED_V12'] if round==1 else ['METERED_V12','METERED_V11','GOVERNED','PROXY','DIRECT']):
  for kind,upstream in workloads.items():
   key={'DIRECT':None,'PROXY':None,'GOVERNED':caller,'METERED_V11':v11,'METERED_V12':v12}[group];path=request_path(upstream,kind) if group=='DIRECT' else routes[group,kind]['path']
   for n in range(8):assert request((demo if group=='DIRECT' else gateways[n%2])+path,key)[0]==200,(group,kind,'warmup')
   before=sample_resources();slots=threading.BoundedSemaphore(16);start=time.perf_counter();rows=[];lock=threading.Lock();planned=100;rate=50
   def call(n):
    try:
     result=request((demo if group=='DIRECT' else gateways[n%2])+path,key)
     with lock:rows.append((n,*result))
    finally:slots.release()
   with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
    for n in range(planned):
     delay=start+n/rate-time.perf_counter()
     if delay>0:time.sleep(delay)
     if slots.acquire(False):pool.submit(call,n)
     else:rows.append((n,'CLIENT_SHED',0,0))
   elapsed=time.perf_counter()-start;after=sample_resources();success=[r[2] for r in rows if r[1]==200];alllat=[r[2] for r in rows if isinstance(r[1],int)];pct=lambda xs,p:sorted(xs)[min(len(xs)-1,int(len(xs)*p))] if xs else None
   from collections import Counter
   counts=dict(Counter(str(x[1]) for x in rows));report={'round':round,'group':group,'kind':kind,'planned':planned,'sent':planned-counts.get('CLIENT_SHED',0),'completed':len(alllat),'clientShed':counts.get('CLIENT_SHED',0),'statusCounts':counts,'seconds':elapsed,'completedQps':len(alllat)/elapsed,'successQps':len(success)/elapsed,'successLatency':{str(p):pct(success,p) for p in [.5,.95,.99]},'allLatency':{str(p):pct(alllat,p) for p in [.5,.95,.99]},'resourcesBefore':before,'resourcesAfter':after,'responseBytes':sorted(set(r[3] for r in rows if r[1]==200))};reports.append(report);raw.extend([[round,group,kind,*r] for r in rows]);print(group+' '+kind+' '+str(counts),flush=True)
   assert len(success)==planned,report
path=c.ROOT/'docs/acceptance/evidence';path.mkdir(parents=True,exist_ok=True)
with (path/('v12-d-gateway'+suffix+'.csv')).open('w') as f:w=csv.writer(f);w.writerow(['round','group','kind','sequence','status','latencyMs','bytes']);w.writerows(raw)
metrics={}
for i,g in enumerate(gateways):
 for metric in ['flowgate.quota.hop','jvm.gc.pause','hikaricp.connections.active','flowgate.quota.hop.percentile']:
  code,data=c.http_json(g,'/actuator/metrics/'+metric);metrics[str(i)+':'+metric]={'status':code,'data':data}
l.save('v12-d4-gateway-four-way'+suffix+'.json',{'passed':True,'exitCode':0,'fixedArrivalRate':50,'maxInflight':16,'warmup':8,'rounds':2,'samples':reports,'metrics':metrics,'quotaHopP95':'actual Micrometer percentile gauge in metrics, seconds; fixed low-cardinality route tag','workload':('fixed Demo CPU workload: 10000 SHA-256 digests per request' if args.compute else 'existing Demo fast/slow10ms')+', same method and X-Request-Id length','demoJarSha256':c.file_hash(l.home/'artifacts/flowgate-demo.jar'),'notes':['GOVERNED uses old Caller; METERED uses APP purpose as required; auth overhead is part of measured path','quota sufficiently funded through real subscriptions/order/Grant','not a max throughput test, no0cost claim'],'notExecuted':(['DB-heavy upstream'] if args.compute else ['compute and DB-heavy upstream'])+['GC percentile/histogram','maximum sustainable throughput beyond fixed50rps']});print('D_GATEWAY_BENCHMARK_PASS',flush=True)
