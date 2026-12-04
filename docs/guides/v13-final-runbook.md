# FlowGate V13 隔离验证与排障指南

当前构建可用于隔离验证。生产协议 3 发布保持关闭；运行证明组件不存在自动恢复、准入迁移、退款或配额重新发放的完整工作流。

## 前置与启动

1. 使用 JDK 17 或兼容运行时、Maven、Python 3 和运行中的 Docker。实测使用 MySQL 8.4、Redis 7、RabbitMQ 3.13.7。
2. 在 V13 工作树运行 `mvn -B -ntp verify`。组件验证使用 `python3 scripts/v13-quota-smoke.py`，需要本机 `redis-server` 与 `redis-cli`。
3. 运行 `python3 -B scripts/v13-isolated-chain.py --isolated`。脚本使用新 Docker 容器、随机环回端口和有归属标签的隔离卷，启动两个 Gateway、Control 和 Demo。结束时仅停止该实例，输出证据目录并保留卷。历史快照、权益和运行证明是预置测试数据。
4. 加 `--paired` 在新的隔离环境运行两轮短性能对照。原始样本保存在输出的证据目录。
5. 迁移脚本 `sql/flowgate-v13.sql` 必须显式在完成 V12 基线的独立数据库执行，可重复。用 `SELECT status,runtime_generation FROM fg_quota_recovery_state WHERE id=1;` 核对初始 `CLOSED / 0`，抽查旧余额默认 `SYNC_DB`。

## 手动检查

- Console 打开异步事件，使用「查询 V13 预留」与「查询恢复记录」核对门禁、派发、已结算和归还。缺少表或依赖故障时应显示未知。用只读角色检查分页。
- Portal 切换应用及 API 月度权益，核对总单位、已结算和实时余额状态。实时不确定时应显示未知；验证用户之间不能跨应用查询。
- 检查 Gateway 已验证连接指标 `/actuator/metrics/flowgate.quota.runtime.ready`。该指标不证明任意池可授权。查看真实请求的 200、429、503 及账本、预留、日报的对应记录。
- 复查未迁移权益使用原 V12 路径，旧 V11 独立用量链仍有效。生产版本发布遇到 V13 候选时应出现 `V13_NOT_READY`。

## 恢复边界

- 已授权流水由 Rabbit 批量结算。Broker 停机时保留 Redis 日志。恢复后用连续序号、唯一授权数、余额和日报共同核对。
- Redis 新 run_id 或不可证明尾部完整时应保留冻结预留。记录 DB 与 Redis 水位、持久化状态、共享卷身份和实际 Rabbit 可核验事件。禁止通过改余额、清 Redis 或覆盖门禁来恢复授权。
- V13 迁移和回滚仍未验收。已有 V13 样本不应切回同步模式发放余额；只有证明冻结、最终连续结算与安全归还后才能关闭旧代次。生产切换及旧二进制回滚入口尚未交付。
