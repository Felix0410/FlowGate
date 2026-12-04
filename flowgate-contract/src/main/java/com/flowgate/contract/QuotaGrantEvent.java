package com.flowgate.contract;

import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.List;
import java.util.UUID;
import tools.jackson.databind.JsonNode;

/** Redis 中保留规范字段；Relay 以相同字段次序规范化内容，并添加 SHA-256 摘要。 */
public record QuotaGrantEvent(String chargeId, long reservationId, long epoch, long runtimeGeneration,
        long eventSeq, long applicationId, long principalId, long credentialGeneration, long apiId,
        String routeId, long policyId, long appliedVersion, String snapshotChecksum, String periodUtc,
        int units, long reservedRemainingAfter, long authorizedAtMillis, long requestStartedAtMillis,
        long developerId) {
    private static final long MAX = 9007199254740991L;
    private static final DateTimeFormatter PERIOD = DateTimeFormatter.ofPattern("uuuuMM").withZone(ZoneOffset.UTC);

    public QuotaGrantEvent {
        require(chargeId != null && UUID.fromString(chargeId).toString().equals(chargeId));
        for (long id : new long[]{reservationId,epoch,runtimeGeneration,eventSeq,applicationId,principalId,
                credentialGeneration,apiId,policyId,appliedVersion,developerId}) require(id > 0 && id <= MAX);
        require(routeId != null && !routeId.isBlank() && routeId.length() <= 200);
        require(snapshotChecksum != null && snapshotChecksum.matches("[0-9a-f]{64}"));
        require(units >= 1 && units <= 100 && reservedRemainingAfter >= 0 && reservedRemainingAfter <= 1000000);
        require(authorizedAtMillis > 0 && authorizedAtMillis <= MAX && requestStartedAtMillis > 0
                && authorizedAtMillis >= requestStartedAtMillis && authorizedAtMillis - requestStartedAtMillis <= 5000);
        require(PERIOD.format(Instant.ofEpochMilli(authorizedAtMillis)).equals(periodUtc));
    }

    public static QuotaGrantEvent fromRedis(String raw) {
        require(raw != null && raw.length() <= 2048);
        JsonNode root;
        try {
            root = SnapshotCodec.JSON.readTree(raw);
        } catch (RuntimeException invalid) {
            throw new IllegalArgumentException("无效的 V13 Redis 授权事件", invalid);
        }
        require(root.isArray() && root.size() == 21 && "13".equals(field(root,0)) && "QUOTA_GRANTED".equals(field(root,1)));
        long units = number(root,16);
        require(units <= 100);
        return new QuotaGrantEvent(field(root,2),number(root,3),number(root,4),number(root,5),number(root,6),
                number(root,7),number(root,8),number(root,9),number(root,10),field(root,11),number(root,12),
                number(root,13),field(root,14),field(root,15),(int)units,number(root,17),number(root,18),
                number(root,19),number(root,20));
    }

    public String canonical() {
        return SnapshotCodec.JSON.writeValueAsString(List.of("13","QUOTA_GRANTED",chargeId,
                Long.toString(reservationId),Long.toString(epoch),Long.toString(runtimeGeneration),
                Long.toString(eventSeq),Long.toString(applicationId),Long.toString(principalId),
                Long.toString(credentialGeneration),Long.toString(apiId),routeId,Long.toString(policyId),
                Long.toString(appliedVersion),snapshotChecksum,periodUtc,Integer.toString(units),
                Long.toString(reservedRemainingAfter),Long.toString(authorizedAtMillis),
                Long.toString(requestStartedAtMillis),Long.toString(developerId)));
    }

    public String eventHash() {
        return SnapshotCodec.digest(canonical());
    }

    public String requestFingerprint() {
        return SnapshotCodec.digest(SnapshotCodec.JSON.writeValueAsString(List.of(runtimeGeneration,epoch,reservationId,
                requestStartedAtMillis,principalId,credentialGeneration,applicationId,developerId,apiId,
                periodUtc,routeId,policyId,appliedVersion,snapshotChecksum,units)));
    }

    private static String field(JsonNode array, int index) {
        JsonNode field = array.get(index);
        require(field.isString());
        return field.stringValue();
    }

    private static long number(JsonNode root, int index) {
        String value = field(root,index);
        require(value.matches("0|[1-9][0-9]{0,15}"));
        return Long.parseLong(value);
    }

    private static void require(boolean valid) {
        if (!valid) throw new IllegalArgumentException("无效的 V13 授权事件");
    }
}
