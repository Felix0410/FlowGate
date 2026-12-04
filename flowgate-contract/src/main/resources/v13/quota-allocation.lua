-- 由已提交的 DB 预留驱动。初始化只创建未开放的配额 Hash。
-- KEYS: runtime, reservation。ARGV: generation, run_id, reservation, epoch, app, api, period,
-- cumulative issued, allocation version, operation (INIT/REFILL)。
local function number(raw, min, max)
    if type(raw) ~= 'string' or #raw > 16 or not raw:match('^%d+$') then return nil end
    local value = tonumber(raw)
    if value < min or value > max or string.format('%.0f', value) ~= raw then return nil end
    return value
end
local max = 9007199254740991
local generation, runId, id, epoch, app, api, period, issued, version, action = unpack(ARGV)
if #KEYS ~= 2 or #ARGV ~= 10 or KEYS[1] ~= 'fg:v13:runtime'
    or not number(id, 1, max) or KEYS[2] ~= 'fg:v13:quota:' .. id
    or not number(generation, 1, max) or #runId ~= 40 or not runId:match('^[0-9a-f]+$')
    or not number(epoch, 1, max) or not number(app, 1, max) or not number(api, 1, max)
    or #period ~= 6 or not period:match('^%d+$') or tonumber(period:sub(5)) < 1 or tonumber(period:sub(5)) > 12
    or not number(issued, 1, 1000000) or not number(version, 1, max)
    or (action ~= 'INIT' and action ~= 'REFILL') then
    return 'INVALID_ARGUMENT'
end
-- 1. 校验认可的运行代次和目标 Hash。缺失的活动配额禁止用补充分支创建。
if redis.call('TYPE', KEYS[1]).ok ~= 'hash' then return 'NOT_READY' end
local runtime = redis.call('HMGET', KEYS[1], 'status', 'generation', 'run_id')
if runtime[1] ~= 'READY' or runtime[2] ~= generation or runtime[3] ~= runId then return 'NOT_READY' end
local kind = redis.call('TYPE', KEYS[2]).ok
if kind == 'none' and action == 'INIT' then
    redis.call('HSET', KEYS[2], 'generation', generation, 'status', 'INITIALIZING', 'app', app,
        'api', api, 'period', period, 'epoch', epoch, 'issued_units', issued, 'remaining_units', issued,
        'allocation_version', version, 'next_seq', '0', 'settled_seq', '0', 'cleanup_seq', '0', 'pending_limit', '8192')
    return 'INITIALIZED'
end
if kind ~= 'hash' then return 'NOT_READY' end

-- 2. 累计数不允许回退；同版本重发不重复加额，其内容发生变化则报告冲突。
local old = redis.call('HMGET', KEYS[2], 'generation', 'status', 'app', 'api', 'period', 'epoch',
    'issued_units', 'remaining_units', 'allocation_version')
local applied = number(old[7], 1, 1000000)
local balance = number(old[8], 0, 1000000)
local priorVersion = number(old[9], 1, max)
if old[1] ~= generation or old[3] ~= app or old[4] ~= api or old[5] ~= period or old[6] ~= epoch
    or not applied or not balance or not priorVersion or balance > applied then return 'NOT_READY' end
local nextVersion = tonumber(version)
local cumulative = tonumber(issued)
if nextVersion < priorVersion then return 'STALE_VERSION' end
if nextVersion == priorVersion then
    if cumulative == applied then return 'DUPLICATE' end
    return 'ALLOCATION_CONFLICT'
end
if action ~= 'REFILL' or old[2] ~= 'ACTIVE' or cumulative <= applied then return 'NOT_READY' end

-- 3. 单次写入新累计数及差额。冻结后不能由补充恢复 ACTIVE。
redis.call('HSET', KEYS[2], 'issued_units', issued, 'remaining_units', tostring(balance + cumulative - applied),
    'allocation_version', version)
return 'REFILLED'
