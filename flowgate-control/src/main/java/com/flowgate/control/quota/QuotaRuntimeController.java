package com.flowgate.control.quota;

import com.flowgate.contract.QuotaRuntimeApproval;
import com.flowgate.control.portal.PortalStore;
import com.flowgate.control.security.ApiFailure;
import jakarta.servlet.http.HttpServletRequest;
import java.net.InetAddress;
import java.net.UnknownHostException;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RestController;
import static com.flowgate.control.portal.PortalStore.n;

@RestController
@ConditionalOnProperty(name="FLOWGATE_V13_RUNTIME_ENABLED", havingValue="true")
public class QuotaRuntimeController {
    private final PortalStore db;

    public QuotaRuntimeController(PortalStore db) {
        this.db = db;
    }

    @GetMapping("/internal/quota/v13/runtime")
    public QuotaRuntimeApproval runtime(HttpServletRequest request) throws UnknownHostException {
        if (!InetAddress.getByName(request.getRemoteAddr()).isLoopbackAddress()) {
            throw new ApiFailure(403,"INTERNAL_NETWORK_REQUIRED","计量门禁只允许可信本机网络");
        }
        var row = db.need("SELECT status,runtime_generation,approved_redis_run_id,version FROM fg_quota_recovery_state WHERE id=1");
        return new QuotaRuntimeApproval((String)row.get("status"),n(row,"runtime_generation"),
                (String)row.get("approved_redis_run_id"),n(row,"version"));
    }
}
