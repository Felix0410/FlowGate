-- KEYS: runtime, principal, app, developer, pool pointer, reservation, immutable plan
-- ARGV: runtime generation, run_id, epoch, chargeId, requestStartedAt, principalId,
-- credential generation, appId, developerId, apiId, UTC YYYYMM, routeId,
-- policyId, snapshotVersion, checksum, units, reservationId
local MAX = 9007199254740991
local function integer(raw, low, high)
    if type(raw) ~= 'string' or #raw > 16 or not raw:match('^%d+$') then return nil end
    local value = tonumber(raw)
    if value < low or value > high or string.format('%.0f', value) ~= raw then return nil end
    return value
end
local function unpacked(key, ...)
    return redis.call('HMGET', key, ...)
end
local function current(lease, now)
    local untilAt = integer(lease, 1, MAX)
    return untilAt and now < untilAt
end

-- 1. 连接认可、可信计划和资格全部先验证；失去任何证明都不访问写路径。
local runtime, run, epoch, charge, started, principal, credential, app, developer, api, period,
      route, policy, version, checksum, unitsRaw, reservation = unpack(ARGV)
local units = integer(unitsRaw, 1, 100)
local began = integer(started, 1, MAX)
if #KEYS ~= 7 or #ARGV ~= 17 or not began or not units
    or not integer(runtime, 1, MAX) or not integer(epoch, 1, MAX)
    or not integer(principal, 1, MAX) or not integer(credential, 1, MAX)
    or not integer(app, 1, MAX) or not integer(developer, 1, MAX) or not integer(api, 1, MAX)
    or not integer(policy, 1, MAX) or not integer(version, 1, MAX) or not integer(reservation, 1, MAX)
    or #run ~= 40 or not run:match('^[0-9a-f]+$')
    or #checksum ~= 64 or not checksum:match('^[0-9a-f]+$')
    or #charge ~= 36 or not charge:match('^[0-9a-f]+%-[0-9a-f]+%-[0-9a-f]+%-[0-9a-f]+%-[0-9a-f]+$')
    or #route < 1 or #route > 200 or not period:match('^%d%d%d%d%d%d$') then
    return {'INVALID_ARGUMENT'}
end
if KEYS[1] ~= 'fg:v13:runtime' or KEYS[2] ~= 'fg:v13:principal:' .. principal
    or KEYS[3] ~= 'fg:v13:app:' .. app or KEYS[4] ~= 'fg:v13:developer:' .. developer
    or KEYS[5] ~= 'fg:v13:pool:' .. app .. ':' .. api .. ':' .. period
    or KEYS[6] ~= 'fg:v13:quota:' .. reservation or KEYS[7] ~= 'fg:v13:plan:' .. version .. ':' .. policy .. ':' .. route then
    return {'INVALID_ARGUMENT'}
end
for i = 1, 7 do
    if redis.call('TYPE', KEYS[i]).ok ~= 'hash' then return {'NOT_READY'} end
end
local time = redis.call('TIME')
local now = tonumber(time[1]) * 1000 + math.floor(tonumber(time[2]) / 1000)
local nowRaw = string.format('%.0f', now)
if began > now or now - began > 5000 then return {'RETRY_EXPIRED'} end

local gate = unpacked(KEYS[1], 'status', 'generation', 'run_id')
if gate[1] ~= 'READY' or gate[2] ~= runtime or gate[3] ~= run then return {'NOT_READY'} end
local plan = unpacked(KEYS[7], 'generation', 'checksum', 'api', 'units', 'scope', 'lease_until')
if plan[1] ~= runtime or plan[2] ~= checksum or plan[3] ~= api or plan[4] ~= unitsRaw
    or not plan[5] or #plan[5] == 0 or not current(plan[6], now) then return {'NOT_READY'} end
local identity = unpacked(KEYS[2], 'generation', 'status', 'lease_until', 'app', 'credential_generation', 'scope:' .. plan[5])
local application = unpacked(KEYS[3], 'generation', 'status', 'lease_until', 'developer', 'owner_status')
local workspace = unpacked(KEYS[4], 'generation', 'status', 'lease_until')
for _, projection in ipairs({identity, application, workspace}) do
    if projection[1] ~= runtime or not current(projection[3], now) then return {'NOT_READY'} end
end
if identity[4] ~= app or application[4] ~= developer then return {'NOT_READY'} end
if identity[2] == 'REVOKED' or identity[5] ~= credential then return {'APP_TOKEN_REVOKED'} end
if application[2] == 'DISABLED' or application[5] == 'DISABLED' then return {'APP_DISABLED'} end
if workspace[2] == 'DISABLED' then return {'DEVELOPER_DISABLED'} end
if identity[2] ~= 'ACTIVE' or application[2] ~= 'ACTIVE'
    or application[5] ~= 'ACTIVE' or workspace[2] ~= 'ACTIVE' then return {'NOT_READY'} end
if identity[6] ~= '1' then return {'INSUFFICIENT_SCOPE'} end

local pointer = unpacked(KEYS[5], 'generation', 'status', 'reservation', 'epoch', 'effective_at', 'expires_at', 'lease_until', 'exhausted_version')
local effective = integer(pointer[5], 1, MAX)
local expires = integer(pointer[6], 1, MAX)
if pointer[1] ~= runtime or pointer[2] ~= 'ACTIVE' or pointer[3] ~= reservation or pointer[4] ~= epoch
    or not effective or not expires or now < effective or now >= expires or not current(pointer[7], now) then
    return {'NOT_READY'}
end
local pool = unpacked(KEYS[6], 'generation', 'status', 'app', 'api', 'period', 'epoch',
    'remaining_units', 'next_seq', 'settled_seq', 'pending_limit', 'allocation_version', 'cleanup_seq', 'issued_units')
local remaining = integer(pool[7], 0, 1000000)
local seq = integer(pool[8], 0, MAX - 1)
local settled = integer(pool[9], 0, MAX)
local limit = integer(pool[10], 1, 8192)
local cleanup = integer(pool[12], 0, MAX)
local issued = integer(pool[13], 1, 1000000)
if pool[1] ~= runtime or pool[2] ~= 'ACTIVE' or pool[3] ~= app or pool[4] ~= api or pool[5] ~= period
    or pool[6] ~= epoch or not remaining or not seq or not settled or not limit or not cleanup or not issued
    or not integer(pool[11], 1, MAX) or cleanup > settled or settled > seq or remaining > issued then
    return {'NOT_READY'}
end

-- 2. 以固定参数核对重试，同一 chargeId 的不同业务参数一律拒绝。
local idemField = 'idem:' .. charge
local fingerprint = cjson.encode({runtime, epoch, reservation, started, principal, credential, app, developer, api,
    period, route, policy, version, checksum, unitsRaw})
local idem = redis.call('HGET', KEYS[6], idemField)
if idem then
    local ok, record = pcall(cjson.decode, idem)
    if not ok or type(record) ~= 'table' or record[1] ~= fingerprint then return {'IDEMPOTENCY_CONFLICT'} end
    if not integer(record[2], 1, seq) or not integer(record[3], 0, issued) then return {'NOT_READY'} end
    return {'DUPLICATE', record[2], record[3]}
end
if seq - settled >= limit or seq - cleanup >= 65536 then return {'BACKLOG_LIMIT'} end
if remaining < units then
    if pointer[8] == pool[11] then return {'QUOTA_EXHAUSTED'} end
    return {'INSUFFICIENT_RESERVED_QUOTA'}
end

-- 3. 在唯一写命令前完成全部编码；扣减、顺序号、事件和幂等回执一起生效。
local nextSeq = string.format('%.0f', seq + 1)
local nextRemaining = tostring(remaining - units)
local eventField = 'event:' .. nextSeq
if redis.call('HEXISTS', KEYS[6], eventField) ~= 0 then return {'NOT_READY'} end
local event = cjson.encode({'13', 'QUOTA_GRANTED', charge, reservation, epoch, runtime, nextSeq, app, principal,
    credential, api, route, policy, version, checksum, period, unitsRaw, nextRemaining, nowRaw, started, developer})
local receipt = cjson.encode({fingerprint, nextSeq, nextRemaining})
redis.call('HSET', KEYS[6], 'remaining_units', nextRemaining, 'next_seq', nextSeq,
    eventField, event, idemField, receipt)
return {'GRANTED', nextSeq, nextRemaining}
