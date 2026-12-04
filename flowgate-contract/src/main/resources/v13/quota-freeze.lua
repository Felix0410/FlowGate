-- KEYS: runtime, reservation。ARGV: generation, run_id, epoch, reservation。
local generation, runId, epoch, id = unpack(ARGV)
if #KEYS ~= 2 or #ARGV ~= 4 or KEYS[1] ~= 'fg:v13:runtime' or KEYS[2] ~= 'fg:v13:quota:' .. id
    or redis.call('TYPE', KEYS[1]).ok ~= 'hash' or redis.call('TYPE', KEYS[2]).ok ~= 'hash' then
    return {'NOT_READY'}
end
local runtime = redis.call('HMGET', KEYS[1], 'status', 'generation', 'run_id')
local pool = redis.call('HMGET', KEYS[2], 'generation', 'epoch', 'status', 'next_seq', 'final_seq')
if (runtime[1] ~= 'READY' and runtime[1] ~= 'RECOVERING') or runtime[2] ~= generation or runtime[3] ~= runId
    or pool[1] ~= generation or pool[2] ~= epoch or not pool[4] or not pool[4]:match('^%d+$') then
    return {'NOT_READY'}
end
if pool[3] == 'FROZEN' and pool[5] == pool[4] then return {'FROZEN', pool[5]} end
if pool[3] ~= 'ACTIVE' and pool[3] ~= 'INITIALIZING' then return {'NOT_READY'} end
redis.call('HSET', KEYS[2], 'status', 'FROZEN', 'final_seq', pool[4])
return {'FROZEN', pool[4]}
