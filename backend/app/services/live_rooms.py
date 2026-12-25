"""Bounded room index shared by admission, health and monitoring."""

import json

from redis.asyncio import Redis

from .state_service import LIVE_ROOMS, ROOM_TTL

# Only admission and startup add candidates. Recheck the authoritative room
# blobs atomically, dropping expired rooms and retained terminal states.
_LIVE = """
local rooms, seats, reserved = 0, 0, 0
for _, key in ipairs(redis.call('SMEMBERS', KEYS[1])) do
    local raw = redis.call('GET', key)
    local room = raw and cjson.decode(raw)
    if room and (room.status == 'LOBBY' or room.status == 'IN_PROGRESS') then
        rooms = rooms + 1
        if #ARGV == 0 then
            seats = seats + redis.call('SCARD', 'session:' .. room.session_id .. ':players')
        end
    elseif room and room.status == 'RESERVED' then
        reserved = reserved + 1
    else
        redis.call('SREM', KEYS[1], key)
    end
end
"""


async def bootstrap(redis: Redis) -> None:
    # Also discover rooms created before the index existed.
    async for key in redis.scan_iter(match="room:??????", count=200):
        await redis.sadd(LIVE_ROOMS, key)
    await counts(redis)


async def counts(redis: Redis) -> tuple[int, int]:
    rooms, seats = await redis.eval(_LIVE + "return {rooms,seats}", 1, LIVE_ROOMS)
    return rooms, seats


async def reserve(redis: Redis, code: str, token: str, limit: int) -> bool:
    return bool(
        await redis.eval(
            _LIVE
            + """
if rooms + reserved >= tonumber(ARGV[1]) then return 0 end
if not redis.call('SET', KEYS[2], ARGV[2], 'EX', 30, 'NX') then return 0 end
redis.call('SADD', KEYS[1], KEYS[2])
return 1
""",
            2,
            LIVE_ROOMS,
            f"room:{code}",
            limit,
            json.dumps({"status": "RESERVED", "session_id": token}),
        )
    )


async def finish(redis: Redis, code: str, token: str, data: dict | None) -> bool:
    return bool(
        await redis.eval(
            """
local raw = redis.call('GET', KEYS[2])
if not raw then return 0 end
local room = cjson.decode(raw)
if room.status ~= 'RESERVED' or room.session_id ~= ARGV[1] then return 0 end
if ARGV[2] == '' then
    redis.call('DEL', KEYS[2])
    redis.call('SREM', KEYS[1], KEYS[2])
else
    redis.call('SET', KEYS[2], ARGV[2], 'EX', ARGV[3])
end
return 1
""",
            2,
            LIVE_ROOMS,
            f"room:{code}",
            token,
            json.dumps(data) if data else "",
            ROOM_TTL,
        )
    )
