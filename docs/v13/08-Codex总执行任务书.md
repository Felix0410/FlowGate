# Codex 一次性实施任务书
目标：在本分支实现完整 V13-A/B/C/D，不反复等待普通实现确认。先检查 git status、HEAD、工作区未提交改动、仓库 AGENTS/开发规范、原源码/SQL/脚本；若用户改动冲突、核心安全边界无法实现或无环境，记录阻塞，不覆盖、不降级安全。阅读本目录00–07；建议类名/参数可调整但业务不变量不可降低。明确当前仅设计，不存在已开发或已测证据。
## 执行顺序
A 数据库迁移、Reservation/Init/Refill/Projection、Lua、契约和 Gateway Reactive 授权、连接门禁基础、前端状态、定向测试；仅隔离环境启用。提交 feat(quota): implement redis quota reservation and admission。
B Relay、RabbitMQ第五链、批量 Settlement、幂等、checkpoint/cleanup、背压、前端诊断、故障测试。提交 feat(quota): implement reliable batched quota settlement。
C 退款/撤权/停用/Scope/OWNER/月份切换、恢复与对账、迁移/回滚、前端完整业务、真实混版与竞态测试；所有门禁通过才允许切主业务。提交 feat(quota): complete recovery and entitlement consistency。
D 完整回归、真实计量压测、稳定性、故障注入、README、docs/guides/v13-final-runbook.md、验收报告与证据索引。提交 test(quota): validate concurrency reliability and performance。
## 代码与 Git 规范
沿用 Spring Boot/Gateway/WebFlux/MyBatis/Redis/Lua/RabbitMQ/Docker，不新增中间件；中文注释充足，复杂逻辑按1/2/3分条。前端每阶段同步真实功能，遵循 docs/standards/frontend-sync-rule.md，不放内部密钥，不伪造成功。使用隔离测试环境；历史数据、原分支/main 不改；不强推、不擅自合并。每阶段验证后更新 docs/progress/v13-*.md（文件/命令/退出码/证据/限制/提交）、同阶段提交。普通参数按压测调整并记原因。最后 git status 检查，推送当前开发分支，确认远端 SHA。
## 禁止
同步 Control/MySQL 正常 V13 热路径；Redis 丢失后直接重发 DB 余额；旧/新双重授权；未结算日志删除；盲 INCRBY 补充；以 DB 旧余额退款；只凭 INFO/run_id 或 Redis 自存 READY 判断数据完整；禁用鉴权、AOF、幂等提高分数；Mock/非计量代理冒充计量；虚构完成、测试或数据。所有不确定状态 fail closed；预留不能证明丢失事件真实消耗，不自动归还或记为已消费。
## 交付验收
可运行源码、可重复 SQL、真实功能与前端、分阶段 Git 提交、完整测试与原始证据、真实新旧性能对照、启动迁移回滚恢复手册、README。最终报告列通过/未通过/未运行、资源限制与风险；未达目标如实报告，不把设计说成实现。