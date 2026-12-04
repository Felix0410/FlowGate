# V13-B 独立消息链及批量结算
状态：独立 RabbitMQ 第五链、定向结算与诊断已实现；真实 Broker 故障和待确认容量指标待实测。

- Relay 通过 DB 到期索引和 owner/fence 租约读取连续事件，使用认可的 Redis 实例。发布确认后仍以 MySQL 水位为准，未结算批次可重发。
- 批次携带确定性事件摘要，消费按 APP → 余额 → 预留上锁，以 chargeId 和池内序号去重。在同一事务中批插账本、推进余额及水位、增加 UTC 日报。
- Lua checkpoint 按已提交 DB 连续水位推进。仅删除已结算、超过十分钟保留窗的日志和幂等回执。
- Console 异步事件页提供 V13 门禁、预留及结算水位分页。Portal 将待结算未知与已结算日报分开展示。

| 验证 | 结果 |
|---|---|
| `mvn -o -B -ntp verify`（允许测试端口） | 退出 0，105 项 |
| `scripts/v13-quota-smoke.py`（独立原生 Redis 8.2.6） | 退出 0，拒绝未提交的未来水位，保留未到期幂等回执和未结算日志 |
| V12 Portal、V11-E Console 的 Node 检查 | 退出 0 |

真实 Rabbit Confirm/ACK 丢失、积压、Poison 运营重放、Redis 全局池数及内存容量门禁仍待验证或实现。逐池确认方式尚无吞吐证据。V13 业务发布依旧关闭。
