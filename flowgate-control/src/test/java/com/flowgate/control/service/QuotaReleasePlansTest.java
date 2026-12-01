package com.flowgate.control.service;

import com.flowgate.contract.QuotaPolicy;
import com.flowgate.contract.RouteSpec;
import com.flowgate.contract.Snapshot;
import com.flowgate.contract.SnapshotCodec;
import com.flowgate.control.security.ApiFailure;
import java.util.List;
import org.junit.jupiter.api.Test;
import static org.junit.jupiter.api.Assertions.*;

class QuotaReleasePlansTest {
    private final QuotaReleasePlans plans = new QuotaReleasePlans();

    @Test
    void reusesExactSnapshotAndRejectsModifiedPayloadOnCacheHit() {
        String json = snapshot(1, "original");
        var first = plans.resolve(1, json, "metered");
        assertSame(first, plans.resolve(1, new String(json.toCharArray()), "metered"));
        assertEquals("original", first.requiredScope());
        assertEquals(QuotaPolicy.Mode.NONE, first.plan().mode());
        assertThrows(IllegalArgumentException.class,
                () -> plans.resolve(1, json.replace("original", "modified"), "metered"));
        assertSame(first, plans.resolve(1, json, "metered"));
        assertThrows(ApiFailure.class, () -> plans.resolve(1, json, "unknown"));
    }

    @Test
    void reloadsHistoricalVersionAfterSlotEviction() {
        String old = snapshot(1, "original");
        String newer = snapshot(5, "changed");
        assertEquals("original", plans.resolve(1, old, "metered").requiredScope());
        assertEquals("changed", plans.resolve(5, newer, "metered").requiredScope());
        assertEquals("original", plans.resolve(1, old, "metered").requiredScope());
    }

    private String snapshot(long version, String scope) {
        var route = new RouteSpec("metered", "GET", "/test", "/demo/fast",
                "http://127.0.0.1:8085", false, scope, 0, version);
        return SnapshotCodec.JSON.writeValueAsString(SnapshotCodec.seal(
                new Snapshot(1, version, "", List.of(), List.of(), List.of(route), List.of(), List.of())));
    }
}
