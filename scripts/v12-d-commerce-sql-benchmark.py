#!/usr/bin/env python3
"""Measure V12-D order and promotion queries against a fresh, disposable MySQL instance."""

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import time

from v11_local_core import ROOT, command, file_hash


FIXTURE = """
CREATE TABLE bench_numbers(n INT PRIMARY KEY);
SET SESSION cte_max_recursion_depth = 100001;
INSERT INTO bench_numbers WITH RECURSIVE seq(n) AS (
    SELECT 1 UNION ALL SELECT n + 1 FROM seq WHERE n < 100000
) SELECT n FROM seq;

INSERT INTO fg_service(id,code,name,upstream_uri,enabled)
VALUES (1,'bench','SQL benchmark','http://127.0.0.1:1',1);
INSERT INTO fg_api(id,service_id,method,public_path,upstream_path,is_public,enabled)
VALUES (1,1,'GET','/bench','/bench',1,1);
INSERT INTO fg_api_category(id,code,name) VALUES (1,'bench','SQL benchmark');
INSERT INTO fg_api_listing(id,api_id,category_id,title,summary,doc_text,status)
VALUES (1,1,1,'SQL benchmark','','','LISTED');
INSERT INTO fg_api_sku(id,listing_id,code,kind,quota_units,price_cents)
VALUES (1,1,'bench','PAID_BASE',100,990);
INSERT INTO fg_principal(id,principal_type,username,role,scopes_json,enabled)
SELECT n,'PORTAL_USER',CONCAT('bench-',n),'PORTAL_USER',JSON_ARRAY(),0 FROM bench_numbers;
INSERT INTO fg_portal_user(principal_id,login_name_normalized,display_name)
SELECT id,username,username FROM fg_principal;
INSERT INTO fg_developer(id,code,name,status) VALUES (1,'bench','SQL benchmark','ACTIVE');
INSERT INTO fg_developer_member(developer_id,principal_id) SELECT 1,n FROM bench_numbers;
INSERT INTO fg_application(id,developer_id,code,name,status)
SELECT n,1,CONCAT('bench-',n),'SQL benchmark','ACTIVE' FROM bench_numbers;

INSERT INTO fg_order(id,order_no,principal_id,developer_id,application_id,api_id,sku_id,
 period_yyyymm,sku_revision,price_cents,units_snapshot,client_request_id,request_fingerprint,
 status,pay_deadline_at,effective_at,expires_at,created_at)
SELECT n,CONCAT('bench-',n),n,1,n,1,1,'202611',1,990,100,CONCAT('bench-order-',n),
 SHA2(CONCAT('bench-order-',n),256),IF(MOD(n,100)=0,'PENDING_PAYMENT','CANCELLED'),
 '2026-11-15','2026-11-01','2026-12-01','2026-11-12 12:00:00'+INTERVAL FLOOR(n/100) SECOND
FROM bench_numbers;
INSERT INTO fg_api_entitlement_slot(application_id,api_id,period_yyyymm,state,holder_type,holder_id)
SELECT application_id,api_id,period_yyyymm,'HELD','ORDER',id
FROM fg_order WHERE status='PENDING_PAYMENT';

INSERT INTO fg_promotion(id,name,sku_id,api_id,sku_revision,quota_units,sku_price_cents,
 promo_price_cents,period_yyyymm,period_policy,begins_at,ends_at,status)
SELECT n,CONCAT('bench-',n),1,1,1,100,990,100,'202611','CURRENT_MONTH',
 '2026-11-02','2026-11-03','ENDED' FROM bench_numbers;
-- One promotion without a stock row exercises the existing inner-join filter at the page boundary.
INSERT INTO fg_promotion(id,name,sku_id,api_id,sku_revision,quota_units,sku_price_cents,
 promo_price_cents,period_yyyymm,period_policy,begins_at,ends_at,status)
SELECT 100001,name,sku_id,api_id,sku_revision,quota_units,sku_price_cents,promo_price_cents,
 period_yyyymm,period_policy,begins_at,ends_at,status FROM fg_promotion WHERE id=50001;
INSERT INTO fg_promo_stock(promotion_id,total_stock)
SELECT id,IF(id=1,10000,100) FROM fg_promotion WHERE id<>50001;
INSERT INTO fg_promo_purchase_intent(id,promotion_id,principal_id,application_id,api_id,sku_id,
 period_yyyymm,client_request_id,request_fingerprint,activity_epoch,sku_revision,quota_units,
 price_cents,effective_at,expires_at,creation_deadline_at,status,created_at)
SELECT n,CASE WHEN n<=10000 THEN 1 ELSE 2+MOD(n,900) END,n,n,1,1,
 '202611',CONCAT('bench-promo-',n),SHA2(CONCAT('bench-promo-',n),256),1,1,100,100,
 '2026-11-01','2026-12-01','2026-11-02 00:05:00','EXPIRED','2026-11-02'
FROM bench_numbers;
INSERT INTO fg_promo_outbox(event_id,intent_id,payload_json,status,attempt_count,created_at)
SELECT CONCAT('d0030000-0000-4000-8000-',LPAD(HEX(id),12,'0')),id,
 JSON_OBJECT('version',1,'eventId',CONCAT('d0030000-0000-4000-8000-',LPAD(HEX(id),12,'0')),
 'intentId',id,'promotionId',promotion_id,'epoch',1,'eventTime','2026-11-02T00:00:00Z'),
 'SENT',1,'2026-11-02' FROM fg_promo_purchase_intent;
INSERT INTO fg_promo_event_consumed(event_id,intent_id,payload_sha256,result)
SELECT event_id,intent_id,SHA2(CAST(payload_json AS CHAR),256),'IGNORED_TERMINAL' FROM fg_promo_outbox;
ANALYZE TABLE fg_order,fg_promotion,fg_promo_purchase_intent,fg_promo_outbox;
"""

ORDER_COLUMNS = (
    "id,order_no,principal_id,application_id,api_id,period_yyyymm,price_cents,"
    "units_snapshot,status,expires_at,created_at"
)
PROMOTION_LIST = (
    "SELECT p.*,s.total_stock,s.reserved,s.sold,l.title FROM fg_promotion p "
    "JOIN fg_promo_stock s ON s.promotion_id=p.id JOIN fg_api_sku sku ON sku.id=p.sku_id "
    "JOIN fg_api_listing l ON l.id=sku.listing_id"
)
QUERIES = {
    "adminOrderUnfilteredKeyset": f"SELECT {ORDER_COLUMNS} FROM fg_order WHERE id>50000 ORDER BY id LIMIT 20",
    "adminOrderFilteredKeyset": f"SELECT {ORDER_COLUMNS} FROM fg_order WHERE id>50000 "
    "AND ('PENDING_PAYMENT' IS NULL OR status='PENDING_PAYMENT') ORDER BY id LIMIT 20",
    "adminOrderDeepOffset": f"SELECT {ORDER_COLUMNS} FROM fg_order "
    "WHERE status='PENDING_PAYMENT' ORDER BY id LIMIT 20 OFFSET 500",
    "adminPromotionKeyset": PROMOTION_LIST + " WHERE p.id>50000 ORDER BY p.id LIMIT 20",
    "adminPromotionDeepOffset": PROMOTION_LIST + " ORDER BY p.id LIMIT 20 OFFSET 50000",
    "adminPromotionEvents": (
        "SELECT o.id,o.event_id,o.intent_id,o.status,o.attempt_count,o.last_error_code,"
        "o.next_attempt_at,o.lease_owner,o.lease_until,c.consumed_at FROM fg_promo_outbox o "
        "JOIN fg_promo_purchase_intent i ON i.id=o.intent_id "
        "LEFT JOIN fg_promo_event_consumed c ON c.event_id=o.event_id "
        "WHERE i.promotion_id=1 ORDER BY o.id DESC LIMIT 100"
    ),
}


OPTIMIZED_PROMOTION_QUERIES = {
    "adminPromotionKeyset": """
        SELECT p.*,l.title
        FROM (
            SELECT candidate.*,s.total_stock,s.reserved,s.sold FROM fg_promotion candidate
            JOIN fg_promo_stock s ON s.promotion_id=candidate.id
            WHERE candidate.id>50000 ORDER BY candidate.id LIMIT 20
        ) p
        JOIN fg_api_sku sku ON sku.id=p.sku_id
        JOIN fg_api_listing l ON l.id=sku.listing_id
        ORDER BY p.id
    """,
    "adminPromotionEvents": """
        SELECT o.id,o.event_id,o.intent_id,o.status,o.attempt_count,o.last_error_code,
               o.next_attempt_at,o.lease_owner,o.lease_until,c.consumed_at
        FROM (
            SELECT outbox.id,outbox.event_id,outbox.intent_id,outbox.status,outbox.attempt_count,
                   outbox.last_error_code,outbox.next_attempt_at,outbox.lease_owner,outbox.lease_until
            FROM fg_promo_outbox outbox
            JOIN fg_promo_purchase_intent i ON i.id=outbox.intent_id
            WHERE i.promotion_id=1 ORDER BY outbox.id DESC LIMIT 100
        ) o
        LEFT JOIN fg_promo_event_consumed c ON c.event_id=o.event_id
        ORDER BY o.id DESC
    """,
}


def measure(sql, queries):
    results = {}
    for name, query in queries.items():
        result = sql(query)
        rows = result.splitlines()
        samples = [sql("EXPLAIN ANALYZE " + query) for _ in range(7)]
        results[name] = {"returnedRows": len(rows), "rowIds": [row.split("\t")[0] for row in rows],
                         "rowsSha256": hashlib.sha256(result.encode()).hexdigest(),
                         "explainAnalyzeSamples": samples}
    return results


def write_cost(sql):
    # Reuse the same 5,000 terminal orders for each sample, then restore their initial state.
    # The server counter includes instance background work and is a redo proxy, not device I/O.
    return [sql("""
        SELECT VARIABLE_VALUE INTO @redo_before FROM performance_schema.global_status
         WHERE VARIABLE_NAME='Innodb_os_log_written';
        SET @started=NOW(6);
        UPDATE fg_order SET status='CLOSED_TIMEOUT' WHERE id<=5050 AND status='CANCELLED';
        SET @changed=ROW_COUNT();
        UPDATE fg_order SET status='CANCELLED' WHERE id<=5050 AND status='CLOSED_TIMEOUT';
        SELECT @changed,ROW_COUNT(),TIMESTAMPDIFF(MICROSECOND,@started,NOW(6)),
               VARIABLE_VALUE-@redo_before FROM performance_schema.global_status
         WHERE VARIABLE_NAME='Innodb_os_log_written';
    """).split("\t") for _ in range(5)]


def main():
    owner = secrets.token_hex(8)
    container = "flowgate-v12-d-sql-" + owner
    volume = container + "-data"
    label = "flowgate.v12-d.owner=" + owner
    image = "mysql:8.4"
    env = dict(os.environ, MYSQL_ROOT_PASSWORD=secrets.token_hex(24))
    env["MYSQL_PWD"] = env["MYSQL_ROOT_PASSWORD"]
    image_id = command(["docker", "image", "inspect", image, "--format", "{{.Id}}"])
    command(["docker", "volume", "create", "--label", label, volume])
    cid = command(["docker", "run", "-d", "--rm", "--pull=never", "--network", "none",
                   "--name", container, "--label", label, "-e", "MYSQL_ROOT_PASSWORD",
                   "-e", "MYSQL_DATABASE=flowgate_bench", "--mount",
                   f"type=volume,src={volume},dst=/var/lib/mysql", image_id], env=env)

    def verify_owner():
        info = json.loads(command(["docker", "inspect", cid]))[0]
        if (info["Config"]["Labels"].get("flowgate.v12-d.owner") != owner
                or info["Name"] != "/" + container or info["HostConfig"]["NetworkMode"] != "none"
                or not any(m.get("Name") == volume and m["Destination"] == "/var/lib/mysql"
                           for m in info["Mounts"])):
            raise RuntimeError("MySQL 容器归属或隔离配置不匹配")
        if command(["docker", "volume", "inspect", volume, "--format",
                    '{{index .Labels "flowgate.v12-d.owner"}}']) != owner:
            raise RuntimeError("MySQL 卷归属不匹配")

    client = ["docker", "exec", "-i", "-e", "MYSQL_PWD", cid, "mysql", "-h", "127.0.0.1",
              "-uroot", "-D", "flowgate_bench", "-NB"]

    def sql(query):
        return command(client, env=env, data="SET time_zone='+00:00';\n" + query.rstrip(";\n ") + ";\n",
                       timeout=180)

    try:
        verify_owner()
        for _ in range(90):
            ready = subprocess.run(client, env=env, input="SELECT 1;", text=True,
                                   capture_output=True, timeout=10)
            if ready.returncode == 0:
                break
            time.sleep(1)
        else:
            raise RuntimeError("独立 MySQL 未在 90 秒内就绪")

        for migration in ("init", "v11", "v12-a", "v12-b", "v12-c"):
            print("安装 " + migration, flush=True)
            sql((ROOT / "sql" / f"flowgate-{migration}.sql").read_text())
        # C adds this nullable FK to B. All order samples use the ordinary order path.
        source_check = sql("""
            SELECT CONSTRAINT_NAME FROM information_schema.CHECK_CONSTRAINTS
            WHERE CONSTRAINT_SCHEMA=DATABASE() AND CHECK_CLAUSE LIKE '%promo_intent_id%'
        """)
        assert source_check.isidentifier()
        sql(f"""ALTER TABLE fg_order DROP CHECK `{source_check}`,
            ADD CONSTRAINT ck_fg_order_source_c CHECK(sku_kind='PAID_BASE' AND
              ((source='PROMOTION' AND promo_intent_id IS NOT NULL)
              OR (source='NORMAL' AND promo_intent_id IS NULL))),
            ADD CONSTRAINT fk_fg_order_promo_intent_c FOREIGN KEY(promo_intent_id)
              REFERENCES fg_promo_purchase_intent(id)""")
        print("生成订单与促销样本", flush=True)
        sql(FIXTURE)
        counts = {table: int(sql("SELECT COUNT(*) FROM " + table)) for table in (
            "fg_order", "fg_promotion", "fg_promo_stock", "fg_promo_purchase_intent",
            "fg_promo_outbox", "fg_promo_event_consumed")}
        assert all(count >= 100000 for count in counts.values())
        print("执行现有查询与写入成本基线", flush=True)
        before = measure(sql, QUERIES)
        writes_before = write_cost(sql)
        print("建立实验索引并复测", flush=True)
        sql("ALTER TABLE fg_order ADD INDEX ix_bench_order_status_id(status,id); ANALYZE TABLE fg_order;")
        after_queries = {**QUERIES, **OPTIMIZED_PROMOTION_QUERIES}
        after = measure(sql, after_queries)
        writes_after = write_cost(sql)
        assert all(before[name]["rowsSha256"] == after[name]["rowsSha256"] for name in QUERIES)
        assert after["adminPromotionKeyset"]["rowIds"][0] == "50002"
        assert after["adminOrderFilteredKeyset"]["rowIds"] == after["adminOrderDeepOffset"]["rowIds"]
        assert after["adminPromotionKeyset"]["rowIds"] == after["adminPromotionDeepOffset"]["rowIds"]
        assert all(len(row) == 4 and row[:2] == ["5000", "5000"]
                   and int(row[2]) > 0 and int(row[3]) >= 0 for row in writes_before + writes_after)
        pages = int(sql("""
            SELECT stat_value FROM mysql.innodb_index_stats WHERE database_name=DATABASE()
            AND table_name='fg_order' AND index_name='ix_bench_order_status_id' AND stat_name='size'
        """))
        result = {
            "observedAt": datetime.now(timezone.utc).isoformat(),
            "sourceHead": command(["git", "rev-parse", "HEAD"]),
            "scriptSha256": file_hash(Path(__file__)),
            "mysqlVersion": sql("SELECT VERSION()"), "imageId": image_id, "owner": owner,
            "network": "none", "volumeRetained": volume, "counts": counts,
            "fixture": "Synthetic rows in newly installed DDL; 1% pending orders, 10k expired intents on the measured promotion, one intentional missing stock row at the cursor boundary",
            "fixtureExecution": "SQL only, no HTTP or Rabbit workers",
            "queries": QUERIES, "optimizedPromotionQueries": OPTIMIZED_PROMOTION_QUERIES,
            "before": before, "after": after,
            "experimentalIndex": "fg_order(status,id)",
            "experimentalIndexBytes": pages * int(sql("SELECT @@innodb_page_size")),
            "writeSampleColumns": ["changedRows", "restoredRows", "elapsedMicroseconds", "instanceRedoBytesDelta"],
            "writeSamplesBefore": writes_before, "writeSamplesAfter": writes_after,
            "writeMeasurementLimit": "Synthetic status updates and restore on one isolated server; redo is not physical device write amplification",
            "exitCode": 0,
        }
    finally:
        verify_owner()
        command(["docker", "stop", cid], timeout=45)
    result["containerStopped"] = True
    (ROOT / "docs/progress/evidence/v12-d3-commerce-sql-100k.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n")
    print("D_COMMERCE_SQL_100K_PASS", flush=True)


if __name__ == "__main__":
    main()
