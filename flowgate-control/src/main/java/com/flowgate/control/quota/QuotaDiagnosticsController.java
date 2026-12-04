package com.flowgate.control.quota;

import com.flowgate.control.portal.PortalStore;
import com.flowgate.control.service.BusinessInputs;
import java.util.List;
import java.util.Map;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.dao.DataAccessException;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.bind.annotation.RestController;

@RestController
public class QuotaDiagnosticsController {
    private final PortalStore db;
    private final boolean settlementEnabled;

    public QuotaDiagnosticsController(PortalStore db,
            @Value("${FLOWGATE_V13_SETTLEMENT_ENABLED:false}") boolean settlementEnabled,
            @Value("${FLOWGATE_V12_ASYNC_ENABLED:false}") boolean v12AsyncEnabled) {
        this.db = db;
        this.settlementEnabled = settlementEnabled && v12AsyncEnabled;
    }

    @GetMapping("/admin/quota/v13/recovery")
    public Object recovery(@RequestParam(defaultValue="0") long afterId, @RequestParam(defaultValue="20") int limit) {
        BusinessInputs.page(afterId,limit);
        try {
            var runtime = db.need("SELECT status,runtime_generation,updated_at FROM fg_quota_recovery_state WHERE id=1");
            var rows = db.rows("""
                    SELECT id,reservation_id,runtime_generation,epoch,db_seq,redis_seq,difference_code,status,
                        created_at,resolved_at FROM fg_quota_reconcile_record WHERE id>? ORDER BY id LIMIT ?
                    """,afterId,limit);
            return Map.of("runtime",runtime,"rows",rows);
        } catch (DataAccessException unavailable) {
            return Map.of("runtime",Map.of("status","UNKNOWN"),"rows",List.of());
        }
    }

    @GetMapping("/admin/quota/v13/reservations")
    public Object reservations(@RequestParam(defaultValue="0") long afterId, @RequestParam(defaultValue="20") int limit) {
        BusinessInputs.page(afterId,limit);
        try {
            var runtime = db.need("SELECT status,runtime_generation,updated_at FROM fg_quota_recovery_state WHERE id=1");
            var rows = db.rows("""
                    SELECT id,application_id,api_id,period_yyyymm,epoch,status,issued_units,settled_units,
                        returned_units,settled_seq,final_seq,updated_at
                    FROM fg_api_quota_reservation WHERE id>? ORDER BY id LIMIT ?
                    """,afterId,limit);
            return Map.of("runtime",runtime,"settlementEnabled",settlementEnabled,"rows",rows);
        } catch (DataAccessException unavailable) {
            return Map.of("runtime",Map.of("status","UNKNOWN"),"settlementEnabled",settlementEnabled,"rows",List.of());
        }
    }
}
