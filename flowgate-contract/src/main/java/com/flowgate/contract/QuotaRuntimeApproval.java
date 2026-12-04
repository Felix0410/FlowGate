package com.flowgate.contract;

/** 仅在内部控制通道上传递 DB 恢复裁决，绝不从 Redis 自身生成此证明。 */
public record QuotaRuntimeApproval(String status, long generation, String runId, long version) {
    public boolean ready() {
        return "READY".equals(status) && generation > 0 && version >= 0
                && runId != null && runId.matches("[0-9a-f]{40}");
    }
}
