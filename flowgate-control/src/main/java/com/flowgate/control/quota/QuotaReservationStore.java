package com.flowgate.control.quota;

import com.flowgate.control.portal.PortalStore;
import com.flowgate.control.security.ApiFailure;
import java.util.Map;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import static com.flowgate.control.portal.PortalStore.n;

/** MySQL 只划拨已预留额度；调用方必须在事务提交后投影累计额度。 */
@Service
public class QuotaReservationStore {
    private static final long DEFAULT_CHUNK = 4096;
    private final PortalStore db;

    public QuotaReservationStore(PortalStore db) {
        this.db = db;
    }

    public record Allocation(long reservationId, long generation, long epoch, long issued,
                             long version, boolean exhausted) {}

    @Transactional
    public Allocation reserve(long applicationId, long balanceId, long reservationId, long generation, long epoch) {
        // 1. 复用原应用锁后锁余额和预留；调用方不能用旧 worker 的代次补充旧池。
        db.need("SELECT id FROM fg_application WHERE id=? FOR UPDATE", applicationId);
        var balance = db.need("SELECT * FROM fg_api_quota_balance WHERE id=? AND application_id=? FOR UPDATE",
                balanceId, applicationId);
        var runtime = db.need("SELECT runtime_generation,status FROM fg_quota_recovery_state WHERE id=1 FOR SHARE");
        var reservation = db.need("SELECT * FROM fg_api_quota_reservation WHERE id=? AND balance_id=? FOR UPDATE",
                reservationId, balanceId);
        if (!"REDIS_V13".equals(balance.get("metering_mode")) || !"ACTIVE".equals(balance.get("metering_status"))
                || n(balance,"quota_epoch") != epoch || n(reservation,"epoch") != epoch
                || !"READY".equals(runtime.get("status")) || n(runtime,"runtime_generation") != generation
                || n(reservation,"runtime_generation") != generation
                || !(reservation.get("status").equals("ACTIVE") || reservation.get("status").equals("INITIALIZING"))) {
            throw unavailable();
        }

        // 2. 已扣但未结算、未扣和已经持久化但未应用的额度仍在预留内，全部从可划拨额扣除。
        long available = n(balance,"remaining_units");
        for (Map<String, Object> row : db.rows("""
                SELECT issued_units,settled_units,returned_units FROM fg_api_quota_reservation
                WHERE balance_id=? AND status<>'CLOSED' ORDER BY id FOR UPDATE
                """, balanceId)) {
            available -= n(row,"issued_units") - n(row,"settled_units") - n(row,"returned_units");
            if (available < 0) throw unavailable();
        }
        long issued = n(reservation,"issued_units");
        long version = n(reservation,"allocation_version");
        long increment = Math.min(available, DEFAULT_CHUNK);
        if (increment == 0) return new Allocation(reservationId,generation,epoch,issued,version,true);

        // 3. Redis 的 CAS 使用累计 issued 和 version，响应丢失后可安全补发提交值。
        int updated = db.update("""
                UPDATE fg_api_quota_reservation SET issued_units=?,allocation_version=?
                WHERE id=? AND allocation_version=? AND runtime_generation=? AND epoch=?
                """, issued + increment, version + 1, reservationId, version, generation, epoch);
        if (updated != 1) throw unavailable();
        return new Allocation(reservationId,generation,epoch,issued + increment,version + 1,available == increment);
    }

    private ApiFailure unavailable() {
        return new ApiFailure(503,"QUOTA_RESERVATION_UNAVAILABLE","预留额度或运行代次无法确认");
    }
}
