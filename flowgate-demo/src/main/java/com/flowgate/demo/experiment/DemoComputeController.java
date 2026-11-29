package com.flowgate.demo.experiment;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.HexFormat;
import java.util.Map;
import org.springframework.boot.autoconfigure.condition.ConditionalOnProperty;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.RequestHeader;
import org.springframework.web.bind.annotation.RestController;

/** D4隔离性能实验的固定CPU负载，显式启用后才注册路由。 */
@RestController
@ConditionalOnProperty(name = "flowgate.demo.benchmark-enabled", havingValue = "true")
public class DemoComputeController {
    @GetMapping("/demo/compute")
    public Map<String, String> compute(
            @RequestHeader(value = "X-Request-Id", defaultValue = "") String requestId)
            throws NoSuchAlgorithmException {
        MessageDigest sha256 = MessageDigest.getInstance("SHA-256");
        byte[] value = new byte[32];
        for (int i = 0; i < 10_000; i++) {
            value = sha256.digest(value);
        }
        return Map.of("digest", HexFormat.of().formatHex(value), "requestId", requestId);
    }
}
