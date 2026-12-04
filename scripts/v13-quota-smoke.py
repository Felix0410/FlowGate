#!/usr/bin/env python3
"""在独立 Redis 实例验证 Lua 不变量，不走 Gateway 或真实业务计量。"""
import argparse
import concurrent.futures
import datetime as dt
import json
import pathlib
import subprocess
import tempfile
import time
import uuid

ROOT = pathlib.Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "flowgate-contract/src/main/resources/v13"


def smoke(server, cli):
    with tempfile.TemporaryDirectory(prefix="fg-v13-") as work:
        address = pathlib.Path(work) / "redis.sock"
        process = subprocess.Popen([
            server, "--port", "0", "--unixsocket", str(address), "--unixsocketperm", "700",
            "--dir", work, "--appendonly", "yes", "--appendfsync", "always", "--maxmemory-policy", "noeviction",
            "--logfile", str(pathlib.Path(work) / "redis.log"),
        ])
        try:
            for _ in range(100):
                if address.exists():
                    break
                if process.poll() is not None:
                    raise RuntimeError((pathlib.Path(work) / "redis.log").read_text())
                time.sleep(0.02)

            def redis(*args):
                return subprocess.check_output([cli, "-s", str(address), "--raw", *map(str, args)], text=True).strip()

            def put(key, **fields):
                redis("HSET", key, *(value for pair in fields.items() for value in pair))

            def milliseconds():
                return int(time.time() * 1000)

            assert redis("CONFIG", "GET", "appendonly") == "appendonly\nyes"
            assert redis("CONFIG", "GET", "appendfsync") == "appendfsync\nalways"
            assert redis("CONFIG", "GET", "maxmemory-policy") == "maxmemory-policy\nnoeviction"
            run = next(line.split(":")[1] for line in redis("INFO", "server").splitlines() if line.startswith("run_id:"))
            runtime = "fg:v13:runtime"
            principal = "fg:v13:principal:1"
            app = "fg:v13:app:1"
            workspace = "fg:v13:developer:1"
            period = dt.datetime.now(dt.timezone.utc).strftime("%Y%m")
            month_start = dt.datetime.strptime(period, "%Y%m").replace(tzinfo=dt.timezone.utc)
            month_end = (month_start + dt.timedelta(days=32)).replace(day=1)
            pointer = f"fg:v13:pool:1:1:{period}"
            quota = "fg:v13:quota:1"
            plan = "fg:v13:plan:1:1:metered"
            checksum = "a" * 64
            valid_until = milliseconds() + 60000
            put(runtime, generation=1, run_id=run, status="READY")
            put(principal, generation=1, status="ACTIVE", lease_until=valid_until, app=1,
                credential_generation=1, **{"scope:demo": 1})
            put(app, generation=1, status="ACTIVE", lease_until=valid_until, developer=1, owner_status="ACTIVE")
            put(workspace, generation=1, status="ACTIVE", lease_until=valid_until)
            put(pointer, generation=1, status="ACTIVE", reservation=1, epoch=1, lease_until=valid_until,
                effective_at=int(month_start.timestamp() * 1000), expires_at=int(month_end.timestamp() * 1000))
            put(plan, generation=1, checksum=checksum, api=1, units=1, scope="demo", lease_until=valid_until)

            def allocate(issued, version, action):
                return redis("--eval", SCRIPTS / "quota-allocation.lua", runtime, quota, ",",
                             1, run, 1, 1, 1, 1, period, issued, version, action)

            def grant(charge, started, generation=1):
                return redis("--eval", SCRIPTS / "quota-grant.lua", runtime, principal, app, workspace,
                             pointer, quota, plan, ",", generation, run, 1, charge, started, 1, 1,
                             1, 1, 1, period, "metered", 1, 1, checksum, 1, 1).splitlines()[0]

            charge, started = str(uuid.uuid4()), milliseconds() - 1
            assert allocate(2, 1, "REFILL") == "NOT_READY"
            assert allocate(2, 1, "INIT") == "INITIALIZED"
            assert allocate(2, 1, "INIT") == "DUPLICATE"
            assert grant(charge, started) == "NOT_READY"
            put(quota, status="ACTIVE")
            assert grant(charge, started, generation=2) == "NOT_READY"
            assert grant(charge, started) == "GRANTED"
            assert grant(charge, started) == "DUPLICATE"
            assert grant(charge, started - 1) == "IDEMPOTENCY_CONFLICT"
            assert grant(str(uuid.uuid4()), started - 6000) == "RETRY_EXPIRED"
            put(principal, status="REVOKED")
            assert grant(charge, started) == "APP_TOKEN_REVOKED"
            put(principal, status="ACTIVE")
            assert grant(str(uuid.uuid4()), started) == "GRANTED"
            assert grant(str(uuid.uuid4()), started) == "INSUFFICIENT_RESERVED_QUOTA"
            assert allocate(32, 2, "REFILL") == "REFILLED"
            assert allocate(32, 2, "REFILL") == "DUPLICATE"
            assert allocate(33, 2, "REFILL") == "ALLOCATION_CONFLICT"
            put(pointer, exhausted_version=2)
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
                results = list(executor.map(lambda _: grant(str(uuid.uuid4()), milliseconds() - 1), range(96)))
            assert results.count("GRANTED") == 30
            assert results.count("QUOTA_EXHAUSTED") == 66
            assert redis("HMGET", quota, "remaining_units", "next_seq") == "0\n32"
            assert all(redis("HEXISTS", quota, f"event:{seq}") == "1" for seq in range(1, 33))
            def checkpoint(seq):
                return redis("--eval", SCRIPTS / "quota-checkpoint.lua", runtime, quota, ",", 1, run, 1, 1, seq)

            assert checkpoint(33) == "CHECKPOINT_CONFLICT"
            assert checkpoint(1) == "CHECKPOINTED"
            assert redis("HMGET", quota, "settled_seq", "cleanup_seq") == "1\n0"
            assert redis("HEXISTS", quota, f"idem:{charge}") == "1"
            old_event = json.loads(redis("HGET", quota, "event:1"))
            old_event[18] = str(milliseconds() - 601000)
            put(quota, **{"event:1": json.dumps(old_event)})
            assert checkpoint(1) == "CHECKPOINTED"
            assert redis("HMGET", quota, "settled_seq", "cleanup_seq") == "1\n1"
            assert redis("HEXISTS", quota, "event:1") == redis("HEXISTS", quota, f"idem:{charge}") == "0"
            assert redis("HEXISTS", quota, "event:2") == "1"
            assert checkpoint(0) == "STALE_CHECKPOINT"
            print("PASS checkpoint: rejects future/stale sequence, preserves active receipts and unsettled events")
            print("PASS redis_lua: 96 concurrent grant calls, 30 grants, 66 exhausted, 32 contiguous events")
        finally:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=10)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--redis-server", default="redis-server")
    parser.add_argument("--redis-cli", default="redis-cli")
    options = parser.parse_args()
    smoke(options.redis_server, options.redis_cli)
