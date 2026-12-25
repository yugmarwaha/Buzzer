"""Recoverable question deadlines. A due item stays visible until its transition commits."""

import asyncio
import json
import os
import time
import uuid

import structlog

from . import state_service as state

GRACE = 0.5
POLL = 0.05
logger = structlog.get_logger()


async def arm(redis, code, room, session_id, question, seconds):
    """Called under the room lock. Publish question, room and schedule together."""
    room["timer"] = {
        "version": uuid.uuid4().hex,
        "question_id": question["question_id"],
        "session_id": session_id,
        "deadline": time.time() + seconds,
        "stage": "end",
        "scheduled_by": os.getpid(),
    }
    await state.set_room_state(redis, code, room, current=question)


# Compare the original bytes as well as holding the room lock. A worker suspended
# beyond its lock lease cannot resurrect an ended room or replace a newer timer.
_COMMIT = """
if redis.call('GET', KEYS[1]) ~= ARGV[1] then return 0 end
redis.call('SET',KEYS[1],ARGV[2],'KEEPTTL')
if ARGV[3] == '' then
    redis.call('ZREM',KEYS[2],ARGV[4])
else
    redis.call('ZADD',KEYS[2],ARGV[3],ARGV[4])
end
return 1
"""


async def claim(redis, code, expected):
    """Only the worker that commits the matching stage may announce it."""
    async with state.room_state_lock(redis, code) as held:
        if not held:
            return False
        raw = await redis.get(state._room_key(code))
        room = json.loads(raw) if raw else {}
        if room.get("timer") != expected or time.time() < expected["deadline"]:
            return False
        current = await state.get_current_question(redis, expected["session_id"])
        if (
            room.get("status") != "IN_PROGRESS"
            or room.get("session_id") != expected["session_id"]
            or room.get("question_phase") != "QUESTION"
            or room.get("question_locked")
            or not current
            or current["question_id"] != expected["question_id"]
            or current["question_number"] != room["question_index"] + 1
        ):
            return False
        due = ""
        if expected["stage"] == "end":
            due = expected["deadline"] + GRACE
            room["timer"] = {**expected, "stage": "lock", "deadline": due}
        else:
            room.pop("timer")
            room.update(question_locked=True, timer_remaining_seconds=0.0)
        return bool(
            await redis.eval(
                _COMMIT,
                2,
                state._room_key(code),
                state.DEADLINES,
                raw,
                json.dumps(room),
                due,
                code,
            )
        )


async def process(redis, code, notify):
    room = await state.get_room_state(redis, code)
    timer = (room or {}).get("timer")
    if not timer:
        # An idle room can expire before the scheduler restarts.
        await redis.eval(
            """
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('ZREM', KEYS[2], ARGV[1])
end
""",
            2,
            state._room_key(code),
            state.DEADLINES,
            code,
        )
        return
    if await claim(redis, code, timer):
        logger.info(
            "question_deadline",
            room=code,
            stage=timer["stage"],
            worker=os.getpid(),
            delay_ms=round(1000 * (time.time() - timer["deadline"])),
        )
        await notify(redis, code, timer)


async def run(redis, notify):
    while True:
        try:
            codes = await redis.zrangebyscore(
                state.DEADLINES, "-inf", time.time(), start=0, num=100
            )
            if codes:
                await asyncio.gather(*(process(redis, code, notify) for code in codes))
        except Exception:
            logger.exception("question_scheduler_error")
        await asyncio.sleep(POLL)
