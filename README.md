# FlowGate — API 网关、流量治理与 API 权益平台

**当前版本为 V12-E2 隔离验收候选。** FlowGate 提供 API 接入、动态路由、准入治理、按月配额和 API 权益。订单付款和退款使用模拟业务流程。已完成 E2 的消息恢复、公平调度、对账、工作台分页和管理登录防护。

**V13 分支在隔离环境完成了 Redis 授权、Rabbit 批量结算和短性能对照。** V12 仍是日常运行路径，V13 主业务发布关闭。查看 [V13 总体方案](docs/v13/00-总体开发方案.md)、[当前验收状态](docs/progress/v13-d-acceptance.md) 和 [V13 隔离指南](docs/guides/v13-final-runbook.md)。

## 技术栈与模块

| 模块 | 职责 |
|---|---|
| Contract | 共享请求、配置快照与计量契约 |
| Control | Spring Boot 4 MVC、MyBatis-Plus，管理配置、权益、订单、促销及用量结算 |
| Gateway | Spring Cloud Gateway WebFlux、Reactor Netty、Redis Lua 和 Resilience4j，负责代理、鉴权、限流、配额准入和保护 |
| Demo | 提供隔离测试上游 |

构建使用 **JDK 17** 和 Maven。依赖为 MySQL 8.4、Redis 7、RabbitMQ 3.13。Console、Portal 和验证台为原生 JavaScript 与静态页面，随 Control 打包。

RabbitMQ 四条业务链分别处理 **V11 APP 用量、V12 API 用量、模拟付款权益、促销创单**。Console 的 API 市场显示事件原标识、投递状态、实际消费结果和受控补投入口。V13 隔离构建另有独立额度结算链。

## 本地启动与验证

1. 按项目手册配置私有运行环境。使用 `docker compose -f compose.local.yml up -d` 启动 MySQL、Redis 和 RabbitMQ。已有本机配置可用 `python3 scripts/run-local.py status` 核对状态，用 `python3 scripts/run-local.py start` 启动本机 JVM。 [运行手册](docs/guides/v12-d-final-runbook.md)
2. 首次数据库安装按基础表、V11、V11-C、V12-M、V12-A、V12-B、V12-C 的顺序进行。促销需要 V12-C 的订单兼容迁移。E2 对账索引应在授权维护窗口显式安装。 [SQL 目录](sql/) · [E2 迁移](sql/flowgate-v12-e2.sql)
3. Control 的默认本机端口为 8081，三个入口为 `/console/`、`/portal/`、`/test-console/`。独立演练在包含 JAR、Compose、SQL、脚本和独立证据目录的临时副本执行 `python3 scripts/v12-d-final-smoke.py --init`，以输出的隔离端口为准。
4. Java 回归运行 `mvn -B -ntp verify`。Python 运行 `python3 -B -m unittest discover -s scripts -p 'test_*.py'`。JavaScript 逐个运行 `scripts/*-test.js` 和 `scripts/*-test.mjs`，测试需要本机临时端口。

## 验证与历史

隔离验证包括 Java 97 项、Python 20 项、Node 11 个入口，以及 D/C 冒烟、Rabbit 进程故障、对账规模边界和 1280px / 375px 浏览器抽样。生产容量、发行网络配置和负责人签字待验收。 [实际回归结果](docs/v12-e2/02-回归测试与故障验证报告.md) · [后续手动验收](docs/v12-e2/04-后续手动验收指南.md)

历史阶段文档保留原路径。早期 README 和阶段公告可按 E1 基线读取。 [历史 README](https://github.com/Felix0410/FlowGate/blob/869c86b863b55ce38459c35203727a986e6a8ed3/README.md) · [开发记录](docs/progress/) · [E1 审计](docs/v12-e1/01-项目全量审计报告.md)
