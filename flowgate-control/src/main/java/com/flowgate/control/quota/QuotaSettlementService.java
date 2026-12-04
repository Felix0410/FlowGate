package com.flowgate.control.quota;

import com.flowgate.contract.QuotaPolicy;
import com.flowgate.contract.QuotaSettlementBatch;
import com.flowgate.control.portal.PortalStore;
import com.flowgate.control.security.ApiFailure;
import com.flowgate.control.service.QuotaReleasePlans;
import java.sql.Timestamp;
import java.time.Instant;
import java.time.LocalDate;
import java.time.ZoneOffset;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.TreeMap;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import static com.flowgate.control.portal.PortalStore.n;

@Service
public class QuotaSettlementService {
    private final PortalStore db;
    private final JdbcTemplate jdbc;
    private final QuotaReleasePlans plans;

    public QuotaSettlementService(PortalStore db, JdbcTemplate jdbc, QuotaReleasePlans plans) {
        this.db = db;
        this.jdbc = jdbc;
        this.plans = plans;
    }

    @Transactional
    public void settle(QuotaSettlementBatch batch) {
        // 1. 先定位再按 APP → 余额 → 预留锁定，自始至终使用同一批业务标识。
        var location = db.need("SELECT application_id,balance_id FROM fg_api_quota_reservation WHERE id=?",
                batch.reservationId());
        long app = n(location,"application_id");
        long balanceId = n(location,"balance_id");
        db.need("SELECT id FROM fg_application WHERE id=? FOR UPDATE",app);
        var balance = db.need("SELECT * FROM fg_api_quota_balance WHERE id=? FOR UPDATE",balanceId);
        var reservation = db.need("SELECT * FROM fg_api_quota_reservation WHERE id=? FOR UPDATE",batch.reservationId());
        if (n(reservation,"balance_id") != balanceId || n(reservation,"application_id") != app
                || n(balance,"application_id") != app || n(reservation,"epoch") != batch.epoch()) throw conflict();

        long settled = n(reservation,"settled_seq");
        if (batch.firstSeq() > settled + 1) {
            throw new ApiFailure(503,"V13_SETTLEMENT_GAP","结算批次尚缺前序事件");
        }

        // 2. 完全重复或部分重叠要逐条核对原件；不接受不同内容复用序号或 chargeId。
        long reusedThrough = Math.min(settled,batch.lastSeq());
        if (reusedThrough >= batch.firstSeq()) {
            var previous = db.rows("""
                    SELECT event_seq,charge_id,event_hash FROM fg_api_quota_ledger
                    WHERE reservation_id=? AND event_seq BETWEEN ? AND ? ORDER BY event_seq
                    """,batch.reservationId(),batch.firstSeq(),reusedThrough);
            if (previous.size() != reusedThrough - batch.firstSeq() + 1) throw conflict();
            for (int index = 0; index < previous.size(); index++) {
                var row = previous.get(index);
                var item = batch.events().get(index);
                if (n(row,"event_seq") != item.event().eventSeq() || !item.eventHash().equals(row.get("event_hash"))
                        || !item.event().chargeId().equals(row.get("charge_id"))) throw conflict();
            }
        }
        if (batch.lastSeq() <= settled) return;
        if (!List.of("ACTIVE","DRAINING","FROZEN").contains(reservation.get("status"))
                || reservation.get("final_seq") instanceof Number finalSeq && batch.lastSeq() > finalSeq.longValue()) {
            throw conflict();
        }

        // 3. 一次事务落账、扣 DB 结算余额并更新水位和日报。失败不会留下部分结算。
        long api = n(reservation,"api_id");
        String period = (String)reservation.get("period_yyyymm");
        if (n(balance,"api_id") != api || !period.equals(balance.get("period_yyyymm"))) throw conflict();
        long remaining = n(balance,"remaining_units");
        long total = 0;
        long now = db.nowUtc().toEpochMilli();
        var releases = new java.util.HashMap<Long,Map<String,Object>>();
        var rows = new ArrayList<Object[]>();
        var days = new TreeMap<LocalDate,long[]>();
        int firstNew = Math.toIntExact(settled + 1 - batch.firstSeq());
        for (var item : batch.events().subList(firstNew,batch.events().size())) {
            var event = item.event();
            if (event.applicationId() != app || event.apiId() != api || !period.equals(event.periodUtc())
                    || event.runtimeGeneration() != n(reservation,"runtime_generation")
                    || event.authorizedAtMillis() > now + 5000) throw conflict();

            var release = releases.computeIfAbsent(event.appliedVersion(),version ->
                    db.need("SELECT snapshot_json,sha256 FROM fg_config_release WHERE version=?",version));
            if (!event.snapshotChecksum().equals(release.get("sha256"))) throw conflict();
            var plan = plans.resolve(event.appliedVersion(),(String)release.get("snapshot_json"),event.routeId()).plan();
            if (plan.mode() != QuotaPolicy.Mode.V13_APP_API || plan.apiId() != api || plan.policyId() != event.policyId()
                    || plan.units() != event.units()) throw conflict();
            remaining -= event.units();
            total += event.units();
            Instant authorized = Instant.ofEpochMilli(event.authorizedAtMillis());
            var daily = days.computeIfAbsent(authorized.atOffset(ZoneOffset.UTC).toLocalDate(),day -> new long[2]);
            daily[0] += event.units();
            daily[1]++;
            rows.add(new Object[]{event.chargeId(),event.requestFingerprint(),app,event.principalId(),event.credentialGeneration(),
                    api,event.routeId(),event.appliedVersion(),event.policyId(),period,event.units(),remaining,
                    batch.reservationId(),batch.epoch(),event.eventSeq(),Timestamp.from(authorized),
                    item.eventHash(),event.reservedRemainingAfter()});
        }
        if (remaining < 0 || total > n(reservation,"issued_units") - n(reservation,"settled_units")
                - n(reservation,"returned_units")) throw conflict();

        int[] inserted = jdbc.batchUpdate("""
                INSERT INTO fg_api_quota_ledger
                (charge_id,request_fingerprint,application_id,principal_id,credential_generation,api_id,route_id,
                 applied_version,policy_id,period_yyyymm,units,remaining_units_after,reservation_id,quota_epoch,
                 event_seq,authorized_at,settled_at,metering_source,event_hash,reserved_remaining_after)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,UTC_TIMESTAMP(3),'REDIS_V13',?,?)
                """,rows);
        if (inserted.length != rows.size()) throw conflict();
        for (int count : inserted) if (count != 1 && count != java.sql.Statement.SUCCESS_NO_INFO) throw conflict();
        if (db.update("""
                UPDATE fg_api_quota_balance SET remaining_units=remaining_units-?,version=version+1
                WHERE id=? AND remaining_units>=?
                """,total,balanceId,total) != 1) throw conflict();
        if (db.update("""
                UPDATE fg_api_quota_reservation SET settled_seq=?,settled_units=settled_units+?
                WHERE id=? AND settled_seq=?
                """,batch.lastSeq(),total,batch.reservationId(),settled) != 1) throw conflict();
        for (var entry : days.entrySet()) {
            db.update("""
                    INSERT INTO fg_api_usage_daily (day_utc,application_id,api_id,authorized_units,grant_count)
                    VALUES (?,?,?,?,?) AS new
                    ON DUPLICATE KEY UPDATE authorized_units=fg_api_usage_daily.authorized_units+new.authorized_units,
                        grant_count=fg_api_usage_daily.grant_count+new.grant_count
                    """,entry.getKey(),app,api,entry.getValue()[0],entry.getValue()[1]);
        }
    }

    private ApiFailure conflict() {
        return new ApiFailure(409,"V13_SETTLEMENT_CONFLICT","历史授权与额度池证据不一致");
    }
}
