#!/usr/bin/env python3
"""隔离验证真实 Gateway、Redis AOF、Rabbit 和 MySQL；使用显式构造的历史发布及权益，不是迁移验收。"""
import argparse
import csv
import gzip
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from v12_e4_arrival import run as arrival

ROOT = Path(__file__).resolve().parents[1]


def command(*args, data=None, env=None):
    result = subprocess.run(args, input=data, text=True, env=env, capture_output=True, timeout=45)
    if result.returncode:
        raise RuntimeError(f"{' '.join(args[:2])} returned {result.returncode}")
    return result.stdout.strip()


def wait(call, label, timeout=60):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            if result := call():
                return result
        except (OSError, RuntimeError):
            pass
        time.sleep(0.3)
    raise RuntimeError("未达到 " + label)


def allocate_ports(count):
    handles = [socket.socket() for _ in range(count)]
    try:
        for sock in handles:
            sock.bind(("127.0.0.1", 0))
        return [sock.getsockname()[1] for sock in handles]
    finally:
        for sock in handles:
            sock.close()


def request(port, path, token=None):
    headers = {"Authorization": "Bearer " + token} if token else {}
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def compact(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def run(work, paired=False):
    control, demo, gateway1, gateway2 = allocate_ports(4)
    owner = "fg-v13-" + secrets.token_hex(5)
    mysql_secret, rabbit_secret, internal = [secrets.token_hex(24) for _ in range(3)]
    token = "fgapp_" + secrets.token_urlsafe(32)
    process_list, container_list = [], []

    def start_container(kind, image, mapping, options, server_args=(), variables=None):
        container = command("docker","run","-d","--name",owner+"-"+kind,
                            "--label","io.flowgate.v13.lab="+owner,
                            "-p",f"127.0.0.1::{mapping}",*options,image,*server_args,
                            env=dict(os.environ,**(variables or {})))
        container_list.append(container)
        address = command("docker","port",container,str(mapping))
        return container, int(address.rsplit(":",1)[1])

    def start_java(module, name, options):
        jar = ROOT / module / "target" / f"{module}-0.0.1-SNAPSHOT.jar"
        with (work / (name+".log")).open("w") as log:
            process = subprocess.Popen(["java","-Dflowgate.v13.lab="+owner,"-jar",str(jar)],
                                       env=dict(os.environ,**common,**options),stdout=log,stderr=subprocess.STDOUT)
        process_list.append(process)
        return process

    try:
        mysql, mysql_port = start_container("mysql","mysql:8.4",3306,
            ("-e","MYSQL_ROOT_PASSWORD","-e","MYSQL_DATABASE","-e","MYSQL_USER","-e","MYSQL_PASSWORD",
             "-v",owner+"-mysql:/var/lib/mysql"),
             variables={"MYSQL_ROOT_PASSWORD":mysql_secret,"MYSQL_DATABASE":"flowgate",
                        "MYSQL_USER":"flowgate","MYSQL_PASSWORD":mysql_secret})
        redis, redis_port = start_container("redis","redis:7-alpine",6379,
            ("-v",owner+"-redis:/data"),
            ("redis-server","--appendonly","yes","--appendfsync","always","--maxmemory-policy","noeviction"))
        rabbit, rabbit_port = start_container("rabbit","rabbitmq:3.13.7-management",5672,
            ("-e","RABBITMQ_DEFAULT_USER","-e","RABBITMQ_DEFAULT_PASS","-e","RABBITMQ_DEFAULT_VHOST",
             "-v",owner+"-rabbit:/var/lib/rabbitmq"),
            variables={"RABBITMQ_DEFAULT_USER":"flowgate","RABBITMQ_DEFAULT_PASS":rabbit_secret,
                       "RABBITMQ_DEFAULT_VHOST":"/flowgate-v12"})

        def sql(query):
            return command("docker","exec","-i","-e","MYSQL_PWD",mysql,"mysql","-uroot","-N","flowgate",
                           data="SET time_zone='+00:00';\n"+query,env=dict(os.environ,MYSQL_PWD=mysql_secret))

        def redis_cmd(*args):
            return command("docker","exec",redis,"redis-cli",*map(str,args))

        def put(key, **fields):
            redis_cmd("HSET",key,*(value for item in fields.items() for value in item))

        wait(lambda: sql("SELECT 1") == "1","MySQL")
        for name in ["init","v11","v11-c","v12-m","v12-a","v12-b","v12-c","v12-d-indexes","v12-e2","v13","v13"]:
            sql((ROOT / "sql" / ("flowgate-"+name+".sql")).read_text())
        wait(lambda: command("docker","exec",rabbit,"rabbitmq-diagnostics","-q","check_running") is not None,"RabbitMQ")
        assert redis_cmd("CONFIG","GET","appendfsync") == "appendfsync\nalways"
        assert redis_cmd("CONFIG","GET","maxmemory-policy") == "maxmemory-policy\nnoeviction"
        run_id = next(line.split(":")[1] for line in redis_cmd("INFO","server").splitlines() if line.startswith("run_id:"))
        upstream = f"http://127.0.0.1:{demo}"
        now = datetime.now(timezone.utc)
        period = now.strftime("%Y%m")
        first = now.replace(day=1,hour=0,minute=0,second=0,microsecond=0)
        last = (first+timedelta(days=32)).replace(day=1)
        endpoint = "/api/v13/fast/{id}"
        snapshot = {"schemaVersion":3,"version":1,
                    "services":[{"id":1,"code":"sample","name":"Fixture","upstreamUri":upstream,"enabled":True}],
                    "apis":[{"id":1,"serviceId":1,"method":"GET","publicPath":endpoint,"upstreamPath":"/demo/fast/{id}",
                             "isPublic":False,"requiredScope":"sample:read","enabled":True}],
                    "routes":[{"routeId":"metered","method":"GET","publicPath":endpoint,"upstreamPath":"/demo/fast/{id}",
                               "upstreamUri":upstream,"isPublic":False,"requiredScope":"sample:read","priority":0,"configVersion":1}],
                    "policies":[{"id":1,"code":"quota","type":"USAGE_QUOTA_V13","scope":"ROUTE","enabled":True,
                                 "executionStatus":"ENFORCED_QUOTA_V13","parametersJson":'{"unitsPerCall":1}'}],
                    "bindings":[{"id":1,"policyId":1,"targetType":"ROUTE","targetId":1,"targetRouteId":"metered"}]}
        if paired:
            v12_endpoint = endpoint.replace("/v13/","/v12/")
            snapshot["apis"].append({**snapshot["apis"][0],"id":2,"publicPath":v12_endpoint})
            snapshot["routes"].append({**snapshot["routes"][0],"routeId":"legacy","publicPath":v12_endpoint})
            snapshot["policies"].append({**snapshot["policies"][0],"id":2,"code":"legacy",
                                         "type":"USAGE_QUOTA_V12","executionStatus":"ENFORCED_QUOTA_V12"})
            snapshot["bindings"].append({"id":2,"policyId":2,"targetType":"ROUTE","targetId":2,"targetRouteId":"legacy"})
        checksum = hashlib.sha256(compact(snapshot).encode()).hexdigest()
        snapshot["checksum"] = checksum

        # 1. 在全新、可销毁的数据库建立专用测试快照和余额，业务发布接口继续保持关闭。
        sql(f"""
            INSERT INTO fg_service(id,code,name,upstream_uri,enabled) VALUES(1,'sample','Fixture','{upstream}',1);
            INSERT INTO fg_api(id,service_id,method,public_path,upstream_path,is_public,required_scope,enabled)
                VALUES(1,1,'GET','{endpoint}','/demo/fast/{{id}}',0,'sample:read',1);
            INSERT INTO fg_principal(id,principal_type,username,role,scopes_json,enabled)
                VALUES(1,'APP_CALLER','fixture-app','APP_CALLER','["sample:read"]',1);
            INSERT INTO fg_developer(id,code,name,status) VALUES(1,'sample','Fixture','ACTIVE');
            INSERT INTO fg_application(id,developer_id,code,name,status) VALUES(1,1,'sample','Fixture','ACTIVE');
            INSERT INTO fg_app_principal(principal_id,application_id) VALUES(1,1);
            INSERT INTO fg_app_credential_state(principal_id,generation,enabled) VALUES(1,1,1);
            INSERT INTO fg_config_release(version,snapshot_json,sha256,actor_id)
                VALUES(1,CONVERT(0x{compact(snapshot).encode().hex()} USING utf8mb4),'{checksum}',1);
            UPDATE fg_config_state SET current_version=1,optimistic_version=1 WHERE id=1;
            INSERT INTO fg_entitlement_grant(id,source_type,source_id,application_id,api_id,period_yyyymm,units)
                VALUES(1,'FREE_TRIAL',1,1,1,'{period}',1000);
            INSERT INTO fg_api_subscription(id,application_id,api_id,period_yyyymm,effective_at,expires_at,grant_id,units_snapshot)
                VALUES(1,1,1,'{period}','{first:%Y-%m-%d %H:%M:%S}','{last:%Y-%m-%d %H:%M:%S}',1,1000);
            INSERT INTO fg_api_quota_balance(id,application_id,api_id,period_yyyymm,subscription_id,total_units,
                    remaining_units,metering_mode,quota_epoch)
                VALUES(1,1,1,'{period}',1,1000,1000,'REDIS_V13',1);
            INSERT INTO fg_api_quota_reservation(id,balance_id,application_id,api_id,period_yyyymm,epoch,
                    runtime_generation,issued_units,allocation_version,status)
                VALUES(1,1,1,1,'{period}',1,1,1000,1,'ACTIVE');
            UPDATE fg_quota_recovery_state SET status='READY',runtime_generation=1,version=1,
                approved_redis_run_id='{run_id}' WHERE id=1;
            """)
        if paired:
            sql(f"""
                UPDATE fg_entitlement_grant SET units=5000 WHERE id=1;
                UPDATE fg_api_subscription SET units_snapshot=5000 WHERE id=1;
                UPDATE fg_api_quota_balance SET total_units=5000,remaining_units=5000 WHERE id=1;
                UPDATE fg_api_quota_reservation SET issued_units=5000 WHERE id=1;
                INSERT INTO fg_api(id,service_id,method,public_path,upstream_path,is_public,required_scope,enabled)
                    VALUES(2,1,'GET','{v12_endpoint}','/demo/fast/{{id}}',0,'sample:read',1);
                INSERT INTO fg_entitlement_grant(id,source_type,source_id,application_id,api_id,period_yyyymm,units)
                    VALUES(2,'FREE_TRIAL',2,1,2,'{period}',5000);
                INSERT INTO fg_api_subscription(id,application_id,api_id,period_yyyymm,effective_at,expires_at,
                    grant_id,units_snapshot) VALUES(2,1,2,'{period}','{first:%Y-%m-%d %H:%M:%S}',
                    '{last:%Y-%m-%d %H:%M:%S}',2,5000);
                INSERT INTO fg_api_quota_balance(id,application_id,api_id,period_yyyymm,subscription_id,total_units,
                    remaining_units) VALUES(2,1,2,'{period}',2,5000,5000);
                """)
        issued = 5000 if paired else 1000
        lease_until = int((datetime.now(timezone.utc)+timedelta(seconds=60)).timestamp()*1000)
        redis_cmd("SET","fg:auth:app:"+hashlib.sha256(token.encode()).hexdigest(),
                  compact({"principalId":1,"principalType":"APP_CALLER","scopes":["sample:read"],"credentialGeneration":1}),
                  "EX","300")
        put("fg:v13:runtime",status="READY",generation=1,run_id=run_id)
        put("fg:v13:principal:1",status="ACTIVE",generation=1,lease_until=lease_until,app=1,
            credential_generation=1,**{"scope:sample:read":1})
        put("fg:v13:app:1",status="ACTIVE",generation=1,lease_until=lease_until,developer=1,owner_status="ACTIVE")
        put("fg:v13:developer:1",status="ACTIVE",generation=1,lease_until=lease_until)
        put(f"fg:v13:pool:1:1:{period}",status="ACTIVE",generation=1,lease_until=lease_until,reservation=1,epoch=1,
            effective_at=int(first.timestamp()*1000),expires_at=int(last.timestamp()*1000),exhausted_version=1)
        put("fg:v13:quota:1",status="ACTIVE",generation=1,app=1,api=1,period=period,epoch=1,
            remaining_units=issued,next_seq=0,settled_seq=0,pending_limit=8192,allocation_version=1,cleanup_seq=0,issued_units=issued)
        put("fg:v13:plan:1:1:metered",generation=1,checksum=checksum,api=1,units=1,scope="sample:read",lease_until=lease_until)
        common = {"FG_MYSQL_URL":f"jdbc:mysql://127.0.0.1:{mysql_port}/flowgate?connectionTimeZone=UTC&allowPublicKeyRetrieval=true&sslMode=DISABLED",
                  "FG_MYSQL_PASSWORD":mysql_secret,"FG_REDIS_PORT":str(redis_port),"FLOWGATE_INTERNAL_KEY":internal,
                  "FLOWGATE_V13_RUNTIME_ENABLED":"true","FLOWGATE_CONTROL_URI":f"http://127.0.0.1:{control}",
                  "FLOWGATE_ALLOWED_UPSTREAMS":upstream,"FLOWGATE_DEMO_STATUS_URI":upstream,"FLOWGATE_POLL_MS":"500",
                  "FLOWGATE_RABBITMQ_PORT":str(rabbit_port),"FLOWGATE_RABBITMQ_PASSWORD":rabbit_secret,
                  "FLOWGATE_V12_QUOTA_ENABLED":"true","FLOWGATE_QUOTA_ACTIVATION_ENABLED":"true"}
        start_java("flowgate-demo","demo",{"DEMO_PORT":str(demo)})
        control_proc = start_java("flowgate-control","control",{"CONTROL_PORT":str(control),
                    "FLOWGATE_V12_ASYNC_ENABLED":"true","FLOWGATE_V13_SETTLEMENT_ENABLED":"true"})
        for index, port in enumerate((gateway1,gateway2)):
            start_java("flowgate-gateway",f"gateway{index+1}",{"GATEWAY_PORT":str(port),"FLOWGATE_NODE_ID":owner+str(index)})
        path = "/api/v13/fast/1"
        for port in (gateway1,gateway2):
            wait(lambda: request(port,path)[0] == 401,f"Gateway {port} 已加载私有路由",20)

            def runtime_ready():
                status, payload = request(port,"/actuator/metrics/flowgate.quota.runtime.ready")
                return status == 200 and json.loads(payload)["measurements"][0]["value"] == 1

            wait(runtime_ready,f"Gateway {port} 计量连接验证",20)

        if paired:
            run_paired(work,(gateway1,gateway2),token,path)
            return

        # 2. 暂停控制面，已验证连接和有效投影租约继续授权，两台 Gateway 共用额度。
        control_proc.terminate()
        control_proc.wait(timeout=15)
        started = time.monotonic()
        def measured(index):
            status, body = request((gateway1,gateway2)[index%2],path,token)
            code = ""
            if status != 200 and body.startswith(b"{"):
                code = json.loads(body).get("code","")
            return status, code

        with ThreadPoolExecutor(max_workers=64) as pool:
            by_code = Counter(pool.map(measured,range(10000)))
        outcomes = Counter()
        for (status,_), count in by_code.items():
            outcomes[status] += count
        elapsed = time.monotonic() - started
        print(json.dumps({"burstOutcomes":{f"{status}:{code}":count for (status,code),count in by_code.items()},
                          "elapsedSeconds":elapsed}),flush=True)
        assert outcomes[200] == 1000, outcomes
        assert redis_cmd("HMGET","fg:v13:quota:1","remaining_units","next_seq") == "0\n1000"
        assert sql("SELECT remaining_units FROM fg_api_quota_balance WHERE id=1") == "1000"
        command("docker","exec",rabbit,"rabbitmqctl","stop_app")
        start_java("flowgate-control","control-restart",{"CONTROL_PORT":str(control),
                   "FLOWGATE_V12_ASYNC_ENABLED":"true","FLOWGATE_V13_SETTLEMENT_ENABLED":"true"})
        wait(lambda: request(control,"/status")[0] == 200,"Control 已恢复")
        assert sql("SELECT settled_seq FROM fg_api_quota_reservation WHERE id=1") == "0"
        assert redis_cmd("HGET","fg:v13:quota:1","next_seq") == "1000"
        recovery_started = time.monotonic()
        command("docker","exec",rabbit,"rabbitmqctl","start_app")
        wait(lambda: sql("SELECT settled_seq FROM fg_api_quota_reservation WHERE id=1") == "1000",
             "Rabbit 结算完成",90)
        recovery_seconds = time.monotonic() - recovery_started
        assert sql("SELECT COUNT(*),COUNT(DISTINCT charge_id),SUM(units) FROM fg_api_quota_ledger") == "1000\t1000\t1000"
        assert sql("SELECT authorized_units,grant_count FROM fg_api_usage_daily") == "1000\t1000"
        assert sql("SELECT remaining_units FROM fg_api_quota_balance WHERE id=1") == "0"
        assert sql("SELECT COUNT(*) FROM fg_api_usage_outbox") == "0"

        # 3. 原持久卷重启后 run_id 改变，DB 未重新认可时拒绝继续授权。
        renewed = int((datetime.now(timezone.utc)+timedelta(seconds=60)).timestamp()*1000)
        for key in ("fg:v13:principal:1","fg:v13:app:1","fg:v13:developer:1",f"fg:v13:pool:1:1:{period}","fg:v13:plan:1:1:metered"):
            put(key,lease_until=renewed)
        assert request(gateway1,path,token)[0] == request(gateway2,path,token)[0] == 429
        command("docker","restart","-t","10",redis)
        wait(lambda: redis_cmd("PING") == "PONG","Redis 重启")
        new_run_id = next(line.split(":")[1] for line in redis_cmd("INFO","server").splitlines() if line.startswith("run_id:"))
        assert new_run_id != run_id
        assert redis_cmd("HGET","fg:v13:quota:1","next_seq") == "1000"
        assert request(gateway1,path,token)[0] == request(gateway2,path,token)[0] == 503
        print(json.dumps({"owner":owner,"httpOutcomes":outcomes,"elapsedSeconds":round(elapsed,3),
               "beforeMeasurementGrants":0,"exactConcurrencyPassed":outcomes == {200:1000,429:9000},"dbLedger":1000,"dbDaily":1000,"v12Outbox":0,
               "unapprovedRedisRestart":"503","rabbitRecoverySeconds":round(recovery_seconds,3),
               "redis":"7-alpine AOF always noeviction",
               "limitations":"seeded migration/entitlement/runtime; single burst with Control offline; not a capacity run"}))
    finally:
        for process in process_list:
            if process.poll() is None:
                process.terminate()
        for process in process_list:
            if process.poll() is None:
                process.wait(timeout=20)
        for container in reversed(container_list):
            if command("docker","inspect","-f",'{{index .Config.Labels "io.flowgate.v13.lab"}}',container) == owner:
                command("docker","stop","-t","10",container)
        print("已停止独立实例，保留卷和日志 " + owner + " " + str(work))


def run_paired(work, gateways, token, v13_path):
    # 两轮顺序相反，使用既有 E4 负载器记录计划、实发、拒绝以及原始延迟。
    modes = {"V12":v13_path.replace("/v13/","/v12/"),"V13":v13_path}
    samples = []
    for index, mode in enumerate(("V12","V13","V13","V12"),start=1):
        path = modes[mode]
        rows, profile = arrival(lambda i: (f"http://127.0.0.1:{gateways[i%2]}{path}",token), 100, 500, 64)
        artifact = f"paired-{index}-{mode.lower()}.csv.gz"
        with gzip.open(work / artifact,"wt",newline="") as output:
            writer = csv.writer(output)
            writer.writerow(["index","status","code","latencyMs","bytes","sent","finished","dispatchLagMs"])
            writer.writerows(rows)
        samples.append(dict(mode=mode,raw=artifact,sha256=hashlib.sha256((work / artifact).read_bytes()).hexdigest(),
                            **profile))
    print(json.dumps({"pairedRate":100,"sampleSeconds":5,"profiles":samples}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--isolated",action="store_true",required=True,help="创建新容器、随机环回端口和隔离卷")
    parser.add_argument("--paired",action="store_true",help="运行新旧计量的两轮短对照")
    args = parser.parse_args()
    run(Path(tempfile.mkdtemp(prefix="flowgate-v13-evidence-")),paired=args.paired)
