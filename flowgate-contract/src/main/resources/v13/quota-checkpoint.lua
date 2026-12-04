-- KEYS: runtime, reservation。ARGV: generation, run_id, epoch, reservation, DB settled_seq。
local MAX = 9007199254740991
local function integer(raw)
    if type(raw) ~= 'string' or #raw > 16 or not raw:match('^%d+$') then return nil end
    local value = tonumber(raw)
    if value > MAX or string.format('%.0f', value) ~= raw then return nil end
    return value
end
local generation, runId, epoch, id, committedRaw = unpack(ARGV)
local committed = integer(committedRaw)
if #KEYS ~= 2 or #ARGV ~= 5 or not committed or KEYS[1] ~= 'fg:v13:runtime'
    or KEYS[2] ~= 'fg:v13:quota:' .. id
    or redis.call('TYPE', KEYS[1]).ok ~= 'hash' or redis.call('TYPE', KEYS[2]).ok ~= 'hash' then
    return 'NOT_READY'
end
-- 1. 只接受经 DB 验证的同代水位，超出 Redis 尾部属于恢复异常。
local runtime = redis.call('HMGET', KEYS[1], 'status', 'generation', 'run_id')
local pool = redis.call('HMGET', KEYS[2], 'generation', 'epoch', 'settled_seq', 'cleanup_seq', 'next_seq')
if (runtime[1] ~= 'READY' and runtime[1] ~= 'RECOVERING') or runtime[2] ~= generation or runtime[3] ~= runId
    or pool[1] ~= generation or pool[2] ~= epoch then return 'NOT_READY' end
local settled = integer(pool[3])
local cleaned = integer(pool[4])
local last = integer(pool[5])
if not settled or not cleaned or not last or cleaned > settled or settled > last or committed > last then
    return 'CHECKPOINT_CONFLICT'
end
if committed < settled then return 'STALE_CHECKPOINT' end

-- 2. 只清结算且已超过幂等保留窗口的连续事件；每次最多 100 条。
local t = redis.call('TIME')
local cutoff = tonumber(t[1]) * 1000 + math.floor(tonumber(t[2]) / 1000) - 600000
local deletes = {}
local nextCleaned = cleaned
for seq = cleaned + 1, math.min(cleaned + 100, committed) do
    local key = 'event:' .. string.format('%.0f', seq)
    local event = redis.call('HGET', KEYS[2], key)
    if event then
        local ok, fields = pcall(cjson.decode, event)
        if not ok or type(fields) ~= 'table' or type(fields[3]) ~= 'string'
            or fields[7] ~= string.format('%.0f', seq) or not integer(fields[19]) then
            return 'CHECKPOINT_CONFLICT'
        end
        if integer(fields[19]) > cutoff then break end
        deletes[#deletes + 1] = key
        deletes[#deletes + 1] = 'idem:' .. fields[3]
    end
    nextCleaned = seq
end

-- 3. 清理允许重复；只在 HDEL 后推进清理水位。未确认日志完全不触碰。
if #deletes > 0 then redis.call('HDEL', KEYS[2], unpack(deletes)) end
if nextCleaned ~= cleaned or committed ~= settled then
    redis.call('HSET', KEYS[2], 'settled_seq', committedRaw, 'cleanup_seq', string.format('%.0f', nextCleaned))
end
return 'CHECKPOINTED'
