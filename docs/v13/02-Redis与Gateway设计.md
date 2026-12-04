# 02 Redis 与 Gateway 设计
## Key 与字段
单主节点范围（以下花括号为参数占位，不承诺 Cluster）：fg:v13:runtime（READY/运行代次/认可 run_id/门禁）；fg:v13:developer:{id}、fg:v13:app:{id}、fg:v13:principal:{id}（状态、单调投影版本、凭证代次、scope、owner状态、有效租约截止）；fg:v13:pool:{app}:{api}:{period}（当前 reservation/epoch、状态、资格到期及补充耗尽证明）；fg:v13:quota:{reservationId}（Hash）。
quota 字段：app/api/period/epoch/runtime_generation/status/issued_units(已应用累计 A)/remaining_units/next_seq(末次已授予序号，初始0)/settled_seq/cleanup_seq/allocation_version/pending_limit/expires_at；event:{seq} 完整规范化事件；idem:{chargeId} 指纹、授权时间、结果和 seq。补充元数据 exhausted 仅在 DB 未划拨为0且已应用 DB 最新划拨版本、无待归还/变更后才可使用。租约默认60s，刷新10s；到期判503，缺失投影不冒充403/429。Redis TIME 权威 UTC 时间，校验期末毫秒及可信服务器起始时间，禁止客户端时间决定月份。
## Lua
quota-init/refill/grant/freeze/close/checkpoint/cleanup.lua。所有输入类型、整数边界（Lua 精确整数范围）、key 类型、版本、身份、权限、日期、payload 和返回值必须在首次写入前验证；grant 不遍历 Hash，使用单次多字段 HSET 提交余额+seq+event+idem。伪代码：
  校验经过连接验证的 runtime generation、当前 pool 指针、app/developer/principal 投影和租约、已发布策略、API/Scope、epoch；
  若 idem 存在核对完整指纹，返回原结果（重试仍检查撤销/过期门禁，不重复扣额）；
  校验服务端 requestStartedAt 与固定重试截止时间、积压 next_seq-settled_seq<8192；
  若余额不足：仅在可信耗尽证明下返回 QUOTA_EXHAUSTED，否则 INSUFFICIENT_RESERVED_QUOTA；
  预构造 canonical event 和结果，HSET quota remaining_units newRemaining next_seq newSeq event:newSeq event idem:chargeId result；无后续可能失败写入。
初始化/补充使用累计 issued + 版本 CAS；补充只增加 newIssued-oldApplied；旧版本/重复版本不增加，版本相同内容冲突冻结。初始化跨 Key 时先写未开放 pool、校验完整性后最后打开指针；任意中间失败 fail closed，禁止覆盖已存在活跃数据。冻结应用/开发者/凭证门禁先于 DB 变更；关闭脚本一次冻结并返回 final_seq；checkpoint 只能使用已提交 DB 连续 seq，单调更新；cleanup 仅删除已结算且超过重试窗口事件和 idem，小批有界。
## Gateway
沿用 QuotaAdmissionGlobalFilter order=10，CallerAuthFilter/AdmissionGlobalFilter/Resilience4j/Netty 先后不变；flowgate-contract QuotaPolicy 新增 V13_APP_API，V11/V12 保留原路径。建议 QuotaAuthorizationService、RedisQuotaService、LegacyQuotaClient、QuotaRedisScriptExecutor、QuotaPoolLocator、QuotaRuntimeGuard、QuotaGrantResult、QuotaMetrics。身份与计划仅取服务端路由元数据/认证属性；冻结策略与版本；Redis 检查已认可配置版本/策略摘要，发布及回滚同步投影门禁。使用 ReactiveRedisTemplate/Lettuce，复用连接；不 block/sleep/Future.get/JDBC。正常 V13 不同步调用 Control；冷池/补充不足发有界异步提示+后台扫描，短暂503，不落回 DB；同 chargeId/指纹/epoch/启动时间固定、有界超时重试，不重新生成或跨池重试。网关新 HTTP 请求生成新 UUID；不承诺客户端业务请求幂等。内部重试窗口建议≤5s，idem 保留≥10min且结算完成；超过窗口拒绝再次授权。Redis GRANTED/DUPLICATE→代理一次；真实耗尽429，明确无权益403，凭证失效401/403沿旧契约，未初始化/租约过期/依赖故障/背压/冲突/不确定503。无下游退款。
## 运行与容量
AOF appendonly yes / appendfsync always / noeviction，压测使用此配置；不得宣称绝对灾难零丢失。未结算不 TTL、禁止 KEYS、大 Hash 全扫和长 Lua；内存、池数、日志数、idem 保留、Worker 并发设置全局上限，超限拒绝，不淘汰事件。必须测试断线后未验证连接不可执行（见04）；不能仅定时 INFO 或依靠 Redis 自存 READY。权限隔离、内部密钥不进日志/浏览器。