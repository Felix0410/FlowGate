package com.flowgate.control.service;

import com.flowgate.contract.QuotaPolicy;
import com.flowgate.contract.Snapshot;
import com.flowgate.contract.SnapshotCodec;
import com.flowgate.control.security.ApiFailure;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicReferenceArray;
import org.springframework.stereotype.Component;

/** 按发布历史复用已验证的计量规则，不缓存身份、权益或余额。 */
@Component
public class QuotaReleasePlans {
    private static final int RECENT_RELEASES = 4;

    public record Rule(QuotaPolicy.Plan plan, String requiredScope) {}

    private final AtomicReferenceArray<Release> recent = new AtomicReferenceArray<>(RECENT_RELEASES);

    public Rule resolve(long version, String snapshotJson, String routeId) {
        int slot = Math.floorMod(version, RECENT_RELEASES);
        Release release = recent.get(slot);
        // 1. 调用方每次仍从 MySQL 读取历史发布并校验请求摘要。缓存另比对原始 JSON，
        //    同版本数据变动或历史版本回放都会重新验证，数据库错误不会由缓存掩盖。
        if (release == null || release.version != version || !release.json.equals(snapshotJson)) {
            Snapshot snapshot = SnapshotCodec.JSON.readValue(snapshotJson, Snapshot.class);
            SnapshotCodec.verify(snapshot);
            release = new Release(version, snapshotJson, snapshot);
            recent.set(slot, release);
        }
        // 2. 只缓存快照中存在的路由，陌生 routeId 不会占用缓存空间。
        return release.rule(routeId);
    }

    private static final class Release {
        private final long version;
        private final String json;
        private final Snapshot snapshot;
        private final ConcurrentHashMap<String, Rule> rules = new ConcurrentHashMap<>();

        private Release(long version, String json, Snapshot snapshot) {
            this.version = version;
            this.json = json;
            this.snapshot = snapshot;
        }

        private Rule rule(String routeId) {
            return rules.computeIfAbsent(routeId, key -> {
                var route = snapshot.routes().stream().filter(candidate -> key.equals(candidate.routeId())).findFirst()
                        .orElseThrow(() -> new ApiFailure(409, "CONFIG_VERSION_MISMATCH", "历史计量路由不存在"));
                return new Rule(QuotaPolicy.freeze(snapshot, route), route.requiredScope());
            });
        }
    }
}
