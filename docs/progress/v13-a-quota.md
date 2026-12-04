# V13-A 额度基础设施与 Gateway
状态：基础实现及定向验证通过，运行门禁接线待完成，V13 业务发布关闭。

- 数据库：`sql/flowgate-v13.sql` 增量及唯一键，旧余额仍默认 SYNC_DB。V12 持原余额行锁校验模式与状态。
- Redis：配额初始化、累计划拨 CAS、Lua 原子授权和幂等日志。Gateway 专用 Lettuce 连接关闭自动重连和离线命令队列，V13 路由不回退旧接口。
- Control：预留划拨事务独立于 Redis 请求，历史快照新增协议 3。数据库认可记录到连接发布、初始化/补充扫描、真实撤权投影及主业务切换还未连通。
- Portal：权益页区分已结算用量与实时余额未知；保留原租户边界。

| 验证 | 结果 |
|---|---|
| `mvn -o -B -ntp verify`（允许测试 socket 和 Mockito 附加） | 退出 0，103 项 |
| `python3 -m unittest discover -s scripts`（允许环回测试） | 退出 0，20 项 |
| `node scripts/v12-a-portal-test.mjs` | 退出 0 |
| `python3 scripts/v13-quota-smoke.py`（原生 Redis 8.2.6，AOF always/noeviction） | 退出 0，96 个并发 Lua 调用中 30 个授权、66 个耗尽，累计 32 条连续事件 |
| 独立 MySQL 8.4.9 按仓库基线 SQL 顺序初始化、两次应用 `flowgate-v13.sql` | 退出 0，运行门禁 CLOSED / 0，余额默认 SYNC_DB |

首次受限环境运行 Redis/Python socket 及 Maven Mockito 附加失败；使用独立临时实例获准重跑。协议升级后将“未知协议”断言更新到 4。Lua 并发是组件验证，真实 Gateway/Rabbit、迁移存量数据和连接断开后重连仍待实测。

基础方案见 [额度模型](../v13/01-额度模型与数据库设计.md) 和 [Redis 与 Gateway](../v13/02-Redis与Gateway设计.md)。
