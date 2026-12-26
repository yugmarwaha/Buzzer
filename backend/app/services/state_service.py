"""
Redis-backed game state management with MySQL fallback.

Key namespaces:
  question_deadlines             → sorted set of room codes by next due timestamp
  room:{code}                    → room metadata JSON          TTL: 90 min (reset on any activity)
  session:{id}:players           → Set of active user_ids (capped at the quiz's max_players)
  session:{id}:hosts             → Set of connected HOST socket ids, shared by all workers
  session:{id}:host_away         → flag while a host-disconnect grace period runs
  session:{id}:player:{user_id}  → player metadata JSON
  session:{id}:question          → current question state JSON
  session:{id}:answered:{qid}    → Set of user_ids who answered question qid
  session:{id}:dist:{qid}        → Hash of answer_key → count (e.g. "0"→5, "true"→8)
  advance:{id}:{phase}:{index}   → host_advance claim (SET NX), TTL: 5 s
  lock:room:{code}               → room-state RMW lock (SET NX PX, owner token), TTL: 3 s

The session:{id}:* keys carry SESSION_KEY_TTL, reset on every write. It is a backstop so
keys orphaned by an ended room (see end_room) can't live forever; it is longer than any
real game so a live room never loses them while its room key is kept alive by activity.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime

import structlog
from redis.asyncio import Redis
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.session import GameSession, SessionScore
from ..models.game import Question

logger = structlog.get_logger()

WORKER_ID = uuid.uuid4().hex
LIVE_ROOMS = "live_rooms"
DEADLINES = "question_deadlines"
ROOM_TTL = 90 * 60  # 90 minutes in seconds
SESSION_KEY_TTL = 24 * 60 * 60  # 24 hours: backstop for session:{id}:* keys


# ---------------------------------------------------------------------------
# Key helpers
# ---------------------------------------------------------------------------


def _room_key(code: str) -> str:
    return f"room:{code}"


def _players_key(session_id: str) -> str:
    return f"session:{session_id}:players"


def _player_key(session_id: str, user_id: str) -> str:
    return f"session:{session_id}:player:{user_id}"


def _hosts_key(session_id: str) -> str:
    return f"session:{session_id}:hosts"


def _host_away_key(session_id: str) -> str:
    return f"session:{session_id}:host_away"


def _question_key(session_id: str) -> str:
    return f"session:{session_id}:question"


def _answered_key(session_id: str, question_id: int) -> str:
    return f"session:{session_id}:answered:{question_id}"


def _dist_key(session_id: str, question_id: int) -> str:
    return f"session:{session_id}:dist:{question_id}"


# ---------------------------------------------------------------------------
# Room state
# ---------------------------------------------------------------------------


async def set_room_state(
    redis: Redis, code: str, data: dict, *, current: dict | None = None
) -> None:
    pipe = redis.pipeline()
    pipe.set(_room_key(code), json.dumps(data), ex=ROOM_TTL)
    timer = data.get("timer")
    if timer:
        pipe.zadd(DEADLINES, {code: timer["deadline"]})
    else:
        pipe.zrem(DEADLINES, code)
    if current is not None:
        pipe.set(
            _question_key(data["timer"]["session_id"]),
            json.dumps(current),
            ex=SESSION_KEY_TTL,
        )
    await pipe.execute()


async def get_room_state(redis: Redis, code: str) -> dict | None:
    raw = await redis.get(_room_key(code))
    return json.loads(raw) if raw else None


# Read-modify-write of the room blob: several handlers (advance, lock, timer, disconnect,
# host join, start_game) each read the JSON, change a few fields and write it back, so
# without a lock one can overwrite a newer write (e.g. QUESTION+locked over RESULTS).
# Every such update goes through room_state_lock / update_room_state.
ROOM_LOCK_TTL_MS = 3000  # a crashed holder frees the room after this
ROOM_LOCK_WAIT_S = 4.0  # > TTL, so an expired lock is always picked up before giving up
_ROOM_LOCK_RETRY_S = (0.005, 0.05)  # first and maximum backoff between attempts

# Delete the key only if it still holds our token: a holder whose TTL ran out must not
# release a lock some other handler has taken since.
_RELEASE_LOCK_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
end
return 0
"""


def _room_lock_key(code: str) -> str:
    # Not under room:* so the room-count and health scans never see it.
    return f"lock:room:{code}"


@asynccontextmanager
async def room_state_lock(
    redis: Redis,
    code: str,
    ttl_ms: int = ROOM_LOCK_TTL_MS,
    wait_s: float | None = None,
) -> AsyncIterator[bool]:
    """Short-lived per-room lock (SET NX PX + compare-and-delete release).

    Yields True when held. Inside it do only fast Redis reads/writes of this room's state:
    no DB queries, emits or sleeps (they would hold every other handler of the room up),
    and never take it again (it is not re-entrant: a nested acquire waits for itself and
    then times out). If it can't be acquired within wait_s it logs and yields False, and
    the caller proceeds unlocked (the pre-lock behavior) rather than stalling the game.
    wait_s defaults to ROOM_LOCK_WAIT_S, read at call time. Callers that must not write
    unlocked check the yielded value (or use update_room_state(require_lock=True))."""
    async with _short_lock(
        redis,
        _room_lock_key(code),
        ttl_ms,
        wait_s,
        "room_state_lock_timeout",
        room=code,
    ) as held:
        yield held


@asynccontextmanager
async def _short_lock(
    redis: Redis,
    key: str,
    ttl_ms: int,
    wait_s: float | None,
    timeout_event: str,
    **log_fields,
) -> AsyncIterator[bool]:
    """The SET NX PX lock behind room_state_lock and the player-JSON lock."""
    if wait_s is None:
        wait_s = ROOM_LOCK_WAIT_S
    token = uuid.uuid4().hex
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    delay, max_delay = _ROOM_LOCK_RETRY_S
    acquired = False
    while True:
        if await redis.set(key, token, nx=True, px=ttl_ms):
            acquired = True
            break
        if loop.time() >= deadline:
            logger.warning(timeout_event, wait_s=wait_s, **log_fields)
            break
        await asyncio.sleep(delay)
        delay = min(delay * 2, max_delay)
    try:
        yield acquired
    finally:
        if acquired:
            await redis.eval(_RELEASE_LOCK_LUA, 1, key, token)


class RoomLockBusyError(Exception):
    """update_room_state(require_lock=True) could not get the room lock in time."""


async def update_room_state(
    redis: Redis,
    code: str,
    mutate: Callable[[dict], bool | None],
    require_lock: bool = False,
) -> dict | None:
    """Locked read-modify-write of the room blob. `mutate` changes the dict in place; it
    must be synchronous and do no I/O (it runs while the lock is held). It returns False
    to skip the write (e.g. the room has moved on and the change no longer applies).
    Returns the written state, or None if the room key is gone (never recreated) or
    mutate declined. With require_lock=True it does not fall back to an unlocked write
    when the lock wait times out: it writes nothing and raises RoomLockBusyError."""
    async with room_state_lock(redis, code) as held:
        if require_lock and not held:
            raise RoomLockBusyError(code)
        room_state = await get_room_state(redis, code)
        if room_state is None or mutate(room_state) is False:
            return None
        await set_room_state(redis, code, room_state)
        return room_state


async def refresh_room_ttl(redis: Redis, code: str) -> None:
    """Reset the 90-minute inactivity timer. Called on every WebSocket message."""
    await redis.expire(_room_key(code), ROOM_TTL)


async def delete_room_state(redis: Redis, code: str, session_id: str) -> None:
    """Clean up all keys for a completed/abandoned room."""
    # A start or advance may already have read the room under this lock.
    # Let it finish before deleting so its write cannot undo cleanup.
    async with room_state_lock(redis, code) as held:
        if not held:
            raise RoomLockBusyError(code)
        await _delete_room_keys(redis, code, session_id)


async def _delete_room_keys(redis: Redis, code: str, session_id: str) -> None:
    # Enumerate only this room's seats and question IDs. Remove the index entry
    # and the schedule in the same operation as the room itself.
    await redis.eval(
        """
local raw = redis.call('GET', KEYS[1])
local room = raw and cjson.decode(raw)
if room and room.session_id and room.session_id ~= ARGV[1] then return 0 end
local prefix = 'session:' .. ARGV[1] .. ':'
for _, id in ipairs(redis.call('SMEMBERS', KEYS[2])) do
    redis.call('UNLINK', prefix .. 'player:' .. id)
end
if room and room.question_ids then
    for _, id in ipairs(room.question_ids) do
        redis.call('UNLINK', prefix .. 'answered:' .. id, prefix .. 'dist:' .. id)
    end
end
redis.call('SREM', KEYS[6], KEYS[1])
redis.call('ZREM', KEYS[7], ARGV[2])
return redis.call('UNLINK', KEYS[1], KEYS[2], KEYS[3], KEYS[4], KEYS[5])
""",
        7,
        _room_key(code),
        _players_key(session_id),
        _question_key(session_id),
        _hosts_key(session_id),
        _host_away_key(session_id),
        LIVE_ROOMS,
        DEADLINES,
        session_id,
        code,
    )


ADVANCE_CLAIM_TTL = 5  # seconds


async def claim_advance(
    redis: Redis, session_id: str, from_phase: str, question_index: int
) -> bool:
    """Atomically claim the advance away from one screen (phase + question index).
    True only for the first caller within ADVANCE_CLAIM_TTL; a concurrent duplicate
    advance from the same screen gets False. SET NX is a single Redis command, so two
    handlers running at once can't both win."""
    key = f"advance:{session_id}:{from_phase}:{question_index}"
    return bool(await redis.set(key, "1", nx=True, ex=ADVANCE_CLAIM_TTL))


# ---------------------------------------------------------------------------
# Player management
# ---------------------------------------------------------------------------


# Admit a player only while the room has a free seat. One script, so the size check and
# the add are a single Redis step: concurrent joins can't both take the last seat.
# Returns 1 if the player is in the set afterwards (newly added or already there), 0 if
# the room is full.
_ADD_PLAYER_CAPPED_LUA = """
if redis.call("SISMEMBER", KEYS[1], ARGV[1]) == 1 then
    return 1
end
if redis.call("SCARD", KEYS[1]) >= tonumber(ARGV[2]) then
    return 0
end
redis.call("SADD", KEYS[1], ARGV[1])
return 1
"""


async def add_player(
    redis: Redis,
    session_id: str,
    user_id: str,
    display_name: str,
    is_guest: bool,
    score: int = 0,
    max_players: int | None = None,
) -> bool:
    """Add a player to the room. With max_players, the seat is claimed atomically and a
    full room returns False with nothing written. Without it (rooms created before the
    limit was stored) every player is admitted."""
    player_data = {
        "user_id": user_id,
        "display_name": display_name,
        "is_guest": is_guest,
        "score": score,
        "is_connected": True,
    }
    if max_players is None:
        await redis.sadd(_players_key(session_id), user_id)
    elif not await redis.eval(
        _ADD_PLAYER_CAPPED_LUA, 1, _players_key(session_id), user_id, max_players
    ):
        return False
    await redis.expire(_players_key(session_id), SESSION_KEY_TTL)
    await redis.set(
        _player_key(session_id, user_id), json.dumps(player_data), ex=SESSION_KEY_TTL
    )
    return True


# Both presence and scoring change the same JSON. Keep each read/modify/write
# inside Redis, including when a reconnect races a batch of answers.
_SET_CONNECTED = """
local raw = redis.call('GET', KEYS[1])
if not raw then return 0 end
local player = cjson.decode(raw)
player.is_connected = ARGV[1] == '1'
redis.call('SET', KEYS[1], cjson.encode(player), 'EX', ARGV[2])
return 1
"""


async def set_player_connected(
    redis: Redis, session_id: str, user_id: str, connected: bool
) -> None:
    await redis.eval(
        _SET_CONNECTED,
        1,
        _player_key(session_id, user_id),
        int(connected),
        SESSION_KEY_TTL,
    )


# One bounded call per batch. Decode first so malformed player data cannot
# cause a partial update. Return totals in input order for the private acks.
_APPLY_SCORES = """
local changes = cjson.decode(ARGV[1])
local direction = tonumber(ARGV[2])
local players, totals = {}, {}
for i, change in ipairs(changes) do
    local raw = redis.call('GET', KEYS[i+1])
    players[i] = raw and cjson.decode(raw)
end
for i, change in ipairs(changes) do
    local player = players[i]
    local delta = direction * change[1]
    totals[i] = tostring(delta)
    if player then
        player.score = (player.score or 0) + delta
        totals[i] = tostring(player.score)
        redis.call('SET', KEYS[i+1], cjson.encode(player), 'EX', ARGV[3])
    end
    for _, field in ipairs(change[2]) do
        if redis.call('HINCRBY', KEYS[1], field, direction) <= 0 then
            redis.call('HDEL', KEYS[1], field)
        end
    end
end
redis.call('EXPIRE', KEYS[1], ARGV[3])
return totals
"""


async def apply_scores(
    redis: Redis,
    session_id: str,
    question_id: int,
    changes: dict[str, tuple[float, list[str]]],
    *,
    undo: bool = False,
) -> dict[str, float]:
    keys = [
        _dist_key(session_id, question_id),
        *(_player_key(session_id, uid) for uid in changes),
    ]
    totals = await redis.eval(
        _APPLY_SCORES,
        len(keys),
        *keys,
        json.dumps(list(changes.values())),
        -1 if undo else 1,
        SESSION_KEY_TTL,
    )
    return dict(zip(changes, map(float, totals), strict=True))


async def remove_player(redis: Redis, session_id: str, user_id: str) -> None:
    await redis.srem(_players_key(session_id), user_id)
    await redis.delete(_player_key(session_id, user_id))


async def get_player(redis: Redis, session_id: str, user_id: str) -> dict | None:
    raw = await redis.get(_player_key(session_id, user_id))
    return json.loads(raw) if raw else None


async def get_all_players(redis: Redis, session_id: str) -> list[dict]:
    user_ids = await redis.smembers(_players_key(session_id))
    if not user_ids:
        return []
    keys = [_player_key(session_id, uid) for uid in user_ids]
    players = [json.loads(raw) for raw in await redis.mget(keys) if raw]
    return sorted(players, key=lambda p: p.get("score", 0), reverse=True)


async def get_player_count(redis: Redis, session_id: str) -> int:
    return await redis.scard(_players_key(session_id))


# ---------------------------------------------------------------------------
# Host presence
# ---------------------------------------------------------------------------
#
# Socket IDs include their owning worker so a crash cannot suppress a later
# disconnect pause forever. Each worker renews its shared lease once a second.
def worker_key(worker: str) -> str:
    return f"worker:{worker}:connections"


async def add_host_socket(redis: Redis, session_id: str, sid: str) -> None:
    await redis.sadd(_hosts_key(session_id), f"{WORKER_ID}:{sid}")
    await redis.expire(_hosts_key(session_id), SESSION_KEY_TTL)


async def remove_host_socket(redis: Redis, session_id: str, sid: str) -> None:
    await redis.srem(_hosts_key(session_id), f"{WORKER_ID}:{sid}", sid)


async def host_connected(redis: Redis, session_id: str) -> bool:
    key = _hosts_key(session_id)
    for member in await redis.smembers(key):
        owner, sep, _ = member.partition(":")
        # Unprefixed entries belong to workers running the previous version.
        if (
            not sep
            or owner == WORKER_ID
            or await redis.get(worker_key(owner)) is not None
        ):
            return True
        await redis.srem(key, member)
    return False


async def set_host_away(redis: Redis, session_id: str, ttl_seconds: int) -> None:
    """Mark that players were told the host left (a grace period is running)."""
    await redis.set(_host_away_key(session_id), "1", ex=ttl_seconds)


async def clear_host_away(redis: Redis, session_id: str) -> bool:
    """Clear the mark. True if it was set, so the caller knows players must be told the
    host is back, also when the grace timer runs on another worker."""
    return bool(await redis.delete(_host_away_key(session_id)))


# ---------------------------------------------------------------------------
# Current question state
# ---------------------------------------------------------------------------


async def set_current_question(
    redis: Redis,
    session_id: str,
    question_id: int,
    started_at: datetime,
    time_limit_seconds: int,
    question_number: int,
    total_questions: int,
) -> None:
    data = {
        "question_id": question_id,
        "started_at": started_at.isoformat(),
        "time_limit_seconds": time_limit_seconds,
        "question_number": question_number,
        "total_questions": total_questions,
    }
    await redis.set(_question_key(session_id), json.dumps(data), ex=SESSION_KEY_TTL)


async def get_current_question(redis: Redis, session_id: str) -> dict | None:
    raw = await redis.get(_question_key(session_id))
    return json.loads(raw) if raw else None


# ---------------------------------------------------------------------------
# Answer tracking
# ---------------------------------------------------------------------------


async def answer_window(
    redis: Redis, code: str, session_id: str
) -> tuple[dict | None, dict | None]:
    """Read the phase and current question in the same Redis snapshot."""
    room, question = await redis.mget([_room_key(code), _question_key(session_id)])
    return (
        json.loads(room) if room else None,
        json.loads(question) if question else None,
    )


async def claim_answers(
    redis: Redis, session_id: str, question_id: int, users: list[str]
) -> list[bool]:
    """SADD returns one winner per user, including duplicates in the same batch."""
    key = _answered_key(session_id, question_id)
    pipe = redis.pipeline()
    for uid in users:
        pipe.sadd(key, uid)
    pipe.expire(key, SESSION_KEY_TTL)
    results = await pipe.execute()
    return [bool(value) for value in results[:-1]]


async def claim_answer(
    redis: Redis, session_id: str, question_id: int, user_id: str
) -> bool:
    return (await claim_answers(redis, session_id, question_id, [user_id]))[0]


async def release_answers(
    redis: Redis, session_id: str, question_id: int, users: list[str]
) -> None:
    await redis.srem(_answered_key(session_id, question_id), *users)


async def has_answered(
    redis: Redis, session_id: str, question_id: int, user_id: str
) -> bool:
    return await redis.sismember(_answered_key(session_id, question_id), user_id)


async def get_answered_count(redis: Redis, session_id: str, question_id: int) -> int:
    return await redis.scard(_answered_key(session_id, question_id))


async def get_answer_dist(
    redis: Redis, session_id: str, question_id: int
) -> dict[str, int]:
    """Return the full answer distribution as {answer_key: count}."""
    raw = await redis.hgetall(_dist_key(session_id, question_id))
    return {k: int(v) for k, v in raw.items()}


async def all_players_answered(redis: Redis, session_id: str, question_id: int) -> bool:
    total = await get_player_count(redis, session_id)
    if total == 0:
        return False
    answered = await get_answered_count(redis, session_id, question_id)
    return answered >= total


# ---------------------------------------------------------------------------
# MySQL fallback — restore state after Redis loss
# ---------------------------------------------------------------------------


async def restore_from_mysql(
    db: AsyncSession, redis: Redis, session: GameSession
) -> dict:
    """
    Rebuild Redis state for a session from MySQL after a Redis restart/flush.
    Returns a state dict describing what was restored.
    """
    session_id = session.id

    # Restore cumulative scores per player
    score_rows = await db.execute(
        select(
            SessionScore.user_id,
            func.sum(SessionScore.points_awarded).label("total"),
        )
        .where(SessionScore.session_id == session_id)
        .group_by(SessionScore.user_id)
    )
    player_scores = {row.user_id: row.total for row in score_rows}

    # Determine the last answered question by order_index
    last_answered_result = await db.execute(
        select(Question.order_index)
        .join(SessionScore, SessionScore.question_id == Question.id)
        .where(SessionScore.session_id == session_id)
        .order_by(Question.order_index.desc())
        .limit(1)
    )
    last_order = last_answered_result.scalar_one_or_none()

    # Find the next question to resume on
    if last_order is not None:
        next_q_result = await db.execute(
            select(Question)
            .where(
                Question.game_id == session.game_id,
                Question.order_index > last_order,
            )
            .order_by(Question.order_index)
            .limit(1)
        )
        next_question = next_q_result.scalar_one_or_none()
    else:
        next_q_result = await db.execute(
            select(Question)
            .where(Question.game_id == session.game_id)
            .order_by(Question.order_index)
            .limit(1)
        )
        next_question = next_q_result.scalar_one_or_none()

    logger.warning(
        "redis_state_lost_restored_from_mysql",
        session_id=session_id,
        players_restored=len(player_scores),
        resumed_question_id=next_question.id if next_question else None,
    )

    return {
        "player_scores": player_scores,
        "next_question": next_question,
        "restored": True,
    }
