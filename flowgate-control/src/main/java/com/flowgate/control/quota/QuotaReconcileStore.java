package com.flowgate.control.quota;

import com.flowgate.control.portal.PortalStore;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;
import static com.flowgate.control.portal.PortalStore.n;

/** 记录可证的缺口及冻结量；缺失的授权不作已消费或可重新划拨。 */
@Service
public class QuotaReconcileStore {
    private final PortalStore db;

    public QuotaReconcileStore(PortalStore db) {
        this.db = db;
    }

    @Transactional
    public void recordGap(long id, String owner, long fence, long generation, Long redisFinal) {
        var row = db.one("""
                SELECT epoch,status,settled_seq,issued_units,settled_units,returned_units
                FROM fg_api_quota_reservation
                WHERE id=? AND relay_owner=? AND relay_fence=? AND runtime_generation=?
                    AND relay_lease_until>UTC_TIMESTAMP(3) FOR UPDATE
                """,id,owner,fence,generation);
        if (row == null) return;
        long settled = n(row,"settled_seq");
        Long confirmedFinal = redisFinal != null && redisFinal >= settled ? redisFinal : null;
        // 1. 无法证明最终授权序号时保留原预留，不释放额度、不写伪造流水。
        db.update("""
                UPDATE fg_api_quota_reservation SET status='FROZEN',final_seq=COALESCE(final_seq,?) WHERE id=?
                """,confirmedFinal,id);
        // 2. 在同一预留锁下去重告警；快照只写数值和状态，不包含凭证或原始事件。
        if (db.one("""
                SELECT id FROM fg_quota_reconcile_record WHERE reservation_id=?
                    AND difference_code='REDIS_LOG_GAP' AND status='OPEN' LIMIT 1
                """,id) == null) {
            db.insert("""
                    INSERT INTO fg_quota_reconcile_record
                        (reservation_id,runtime_generation,epoch,db_seq,redis_seq,difference_code,status,snapshot_json)
                    VALUES (?,?,?,?,?,'REDIS_LOG_GAP','OPEN',JSON_OBJECT('reservedUnresolved',?))
                    """,id,generation,n(row,"epoch"),settled,redisFinal,
                    n(row,"issued_units")-n(row,"settled_units")-n(row,"returned_units"));
        }
    }
}
