"""
Concurrency tests against a real Redis server (the other unit tests use a fake).

They prove the claims the in-memory fake can only model: SET NX PX locking, the
compare-and-delete release script, the capped-join script and SADD claims behave as
intended when many coroutines on several connections hit one Redis at once.

Set REDIS_TEST_URL to run them (they are skipped otherwise). The database it names is
FLUSHED before every test, so point it at a throwaway server or a spare db index:

    docker run --rm -d -p 6390:6379 redis:7.0-alpine
    cd tests/unit && REDIS_TEST_URL=redis://localhost:6390/15 \\
        PYTHONPATH=../../backend pytest test_real_redis.py -v
"""

from __future__ import annotations

import asyncio
import os

import pytest
import pytest_asyncio
from redis.asyncio import from_url
from redis.exceptions import MaxConnectionsError

from app.redis_client import create_redis
from app.services import state_service as state

REDIS_TEST_URL = os.environ.get("REDIS_TEST_URL", "")

pytestmark = pytest.mark.skipif(
    not REDIS_TEST_URL, reason="REDIS_TEST_URL is not set (needs a real Redis)"
)

ROOM = "ABCDE1"
SESSION = "s-real"
WRITERS = 40
CLIENTS = 4  # separate connections, as separate worker processes would have


@pytest_asyncio.fixture
async def clients():
    """CLIENTS independent Redis clients on a freshly flushed database."""
    conns = [from_url(REDIS_TEST_URL, decode_responses=True) for _ in range(CLIENTS)]
    await conns[0].flushdb()
    yield conns
    await conns[0].flushdb()
    for c in conns:
        await c.aclose()


def _spread(clients, n):
    """n client picks, round-robin over the connections."""
    return [clients[i % len(clients)] for i in range(n)]


# ---------------------------------------------------------------------------
# Room-state lock
# ---------------------------------------------------------------------------


async def test_concurrent_increments_all_land(clients):
    await state.set_room_state(clients[0], ROOM, {"n": 0})

    def inc(rs: dict) -> None:
        rs["n"] += 1

    await asyncio.gather(
        *(state.update_room_state(c, ROOM, inc) for c in _spread(clients, WRITERS))
    )
    assert (await state.get_room_state(clients[0], ROOM))["n"] == WRITERS


async def test_without_lock_the_same_increments_lose_updates(clients):
    # Control: the unlocked read-modify-write the lock replaces loses updates here too.
    await state.set_room_state(clients[0], ROOM, {"n": 0})

    async def unlocked_inc(c) -> None:
        rs = await state.get_room_state(c, ROOM)
        rs["n"] += 1
        await state.set_room_state(c, ROOM, rs)

    await asyncio.gather(*(unlocked_inc(c) for c in _spread(clients, WRITERS)))
    assert (await state.get_room_state(clients[0], ROOM))["n"] < WRITERS


async def test_lock_is_exclusive_across_connections(clients):
    inside = 0
    peak = 0

    async def worker(c) -> None:
        nonlocal inside, peak
        async with state.room_state_lock(c, ROOM) as held:
            assert held
            inside += 1
            peak = max(peak, inside)
            await asyncio.sleep(0.002)
            inside -= 1

    await asyncio.gather(*(worker(c) for c in _spread(clients, 20)))
    assert peak == 1


async def test_expired_holder_cannot_release_the_next_holders_lock(clients):
    a, b = clients[0], clients[1]
    async with state.room_state_lock(a, ROOM, ttl_ms=50) as held_a:
        assert held_a
        await asyncio.sleep(0.12)  # a's TTL runs out while it still "holds" the lock
        async with state.room_state_lock(b, ROOM, ttl_ms=2000) as held_b:
            assert held_b
            token_b = await b.get("lock:room:" + ROOM)
            assert token_b
    # b released its own lock; a's late release (on leaving the outer block) is a no-op.
    assert await a.get("lock:room:" + ROOM) is None

    # And directly: a's release while b holds must leave b's token in place.
    async with state.room_state_lock(b, ROOM, ttl_ms=2000):
        token_b = await b.get("lock:room:" + ROOM)
        assert (
            await a.eval(state._RELEASE_LOCK_LUA, 1, "lock:room:" + ROOM, "not-b") == 0
        )
        assert await b.get("lock:room:" + ROOM) == token_b


async def test_require_lock_refuses_to_write_when_the_room_is_busy(clients):
    await state.set_room_state(clients[0], ROOM, {"n": 0})
    async with state.room_state_lock(clients[0], ROOM, ttl_ms=3000):
        state.ROOM_LOCK_WAIT_S, saved = 0.05, state.ROOM_LOCK_WAIT_S
        try:
            with pytest.raises(state.RoomLockBusyError):
                await state.update_room_state(
                    clients[1], ROOM, lambda rs: rs.update(n=99), require_lock=True
                )
        finally:
            state.ROOM_LOCK_WAIT_S = saved
    assert (await state.get_room_state(clients[0], ROOM))["n"] == 0


# ---------------------------------------------------------------------------
# Player limit (max_players)
# ---------------------------------------------------------------------------


async def test_concurrent_joins_never_exceed_the_limit(clients):
    limit, joiners = 25, 100
    results = await asyncio.gather(
        *(
            state.add_player(c, SESSION, f"u{i}", f"P{i}", True, max_players=limit)
            for i, c in enumerate(_spread(clients, joiners))
        )
    )
    assert sum(results) == limit
    assert await state.get_player_count(clients[0], SESSION) == limit
    # A refused player left nothing behind; an admitted one has its record.
    for i, admitted in enumerate(results):
        assert (await state.get_player(clients[0], SESSION, f"u{i}") is not None) == (
            admitted
        )


async def test_full_room_still_lets_a_seated_player_back_in(clients):
    c = clients[0]
    assert await state.add_player(c, SESSION, "u1", "A", True, max_players=1)
    assert not await state.add_player(c, SESSION, "u2", "B", True, max_players=1)
    assert await state.add_player(c, SESSION, "u1", "A", True, max_players=1)
    assert await state.get_player_count(c, SESSION) == 1


async def test_a_freed_seat_can_be_taken(clients):
    c = clients[0]
    assert await state.add_player(c, SESSION, "u1", "A", True, max_players=1)
    await state.remove_player(c, SESSION, "u1")
    assert await state.add_player(c, SESSION, "u2", "B", True, max_players=1)


async def test_no_limit_admits_everyone(clients):
    results = await asyncio.gather(
        *(state.add_player(clients[0], SESSION, f"u{i}", "P", True) for i in range(30))
    )
    assert all(results)
    assert await state.get_player_count(clients[0], SESSION) == 30


# ---------------------------------------------------------------------------
# Exactly-once claims
# ---------------------------------------------------------------------------


async def test_concurrent_answer_claims_have_one_winner(clients):
    wins = await asyncio.gather(
        *(state.claim_answer(c, SESSION, 7, "u1") for c in _spread(clients, 50))
    )
    assert sum(wins) == 1
    assert await state.get_answered_count(clients[0], SESSION, 7) == 1


async def test_concurrent_advance_claims_have_one_winner(clients):
    wins = await asyncio.gather(
        *(state.claim_advance(c, SESSION, "QUESTION", 3) for c in _spread(clients, 50))
    )
    assert sum(wins) == 1


async def test_batch_score_undo_preserves_presence_and_other_scores(clients):
    redis = clients[0]
    for uid in ("a", "b"):
        await state.add_player(redis, SESSION, uid, uid, True)
    changes = {"a": (2.5, ["1", "2"]), "b": (1.25, ["2"])}
    totals, _ = await asyncio.gather(
        state.apply_scores(redis, SESSION, 7, changes),
        state.set_player_connected(clients[1], SESSION, "a", False),
    )
    assert totals == {"a": 2.5, "b": 1.25}
    assert await state.get_answer_dist(redis, SESSION, 7) == {"1": 1, "2": 2}
    await state.apply_scores(redis, SESSION, 7, {"b": (5, ["1"])})
    await state.apply_scores(redis, SESSION, 7, changes, undo=True)
    a = await state.get_player(redis, SESSION, "a")
    assert a["score"] == 0 and not a["is_connected"]
    assert (await state.get_player(redis, SESSION, "b"))["score"] == 5
    assert await state.get_answer_dist(redis, SESSION, 7) == {"1": 1}


async def test_concurrent_score_updates_all_count(clients):
    await state.add_player(clients[0], SESSION, "u1", "A", True)
    await asyncio.gather(
        *(
            state.apply_scores(c, SESSION, 7, {"u1": (10, [])})
            for c in _spread(clients, WRITERS)
        )
    )
    assert (await state.get_player(clients[0], SESSION, "u1"))["score"] == 10 * WRITERS


# ---------------------------------------------------------------------------
# Host presence shared between workers
# ---------------------------------------------------------------------------


async def test_host_presence_is_visible_from_every_connection(clients):
    worker_a, worker_b = clients[0], clients[1]
    assert not await state.host_connected(worker_b, SESSION)
    await state.add_host_socket(worker_a, SESSION, "sid-a")
    assert await state.host_connected(worker_b, SESSION)
    # A second host socket on another worker keeps the host "here" when the first goes.
    await state.add_host_socket(worker_b, SESSION, "sid-b")
    await state.remove_host_socket(worker_a, SESSION, "sid-a")
    assert await state.host_connected(worker_a, SESSION)
    await state.remove_host_socket(worker_b, SESSION, "sid-b")
    assert not await state.host_connected(worker_a, SESSION)


async def test_host_away_mark_is_cleared_once(clients):
    await state.set_host_away(clients[0], SESSION, 30)
    cleared = await asyncio.gather(
        *(state.clear_host_away(c, SESSION) for c in _spread(clients, 8))
    )
    assert sum(cleared) == 1


async def test_ending_a_room_removes_presence_keys(clients):
    c = clients[0]
    await state.set_room_state(c, ROOM, {"status": "IN_PROGRESS"})
    await state.add_host_socket(c, SESSION, "sid-a")
    await state.set_host_away(c, SESSION, 30)
    await state.delete_room_state(c, ROOM, SESSION)
    assert await c.keys("*") == []


# ---------------------------------------------------------------------------
# Connection pool under a burst (found by scripts/load_test.py --think-max 0)
# ---------------------------------------------------------------------------

BURST = 300
POOL = 5


async def test_a_burst_larger_than_the_pool_waits_instead_of_failing(clients):
    redis = create_redis(REDIS_TEST_URL, max_connections=POOL, wait_seconds=10)
    try:
        wins = await asyncio.gather(
            *(state.claim_answer(redis, SESSION, 7, f"u{i}") for i in range(BURST))
        )
    finally:
        await redis.aclose()
    assert sum(wins) == BURST
    assert await state.get_answered_count(clients[0], SESSION, 7) == BURST


async def test_the_default_pool_drops_the_same_burst(clients):
    # Control: this is what the app's client did before create_redis.
    redis = from_url(REDIS_TEST_URL, decode_responses=True, max_connections=POOL)
    try:
        results = await asyncio.gather(
            *(state.claim_answer(redis, SESSION, 7, f"u{i}") for i in range(BURST)),
            return_exceptions=True,
        )
    finally:
        await redis.aclose()
    assert any(isinstance(r, MaxConnectionsError) for r in results)
    assert await state.get_answered_count(clients[0], SESSION, 7) < BURST


async def test_capacity_lease_recovery(clients):
    from app.services import live_rooms

    redis = clients[0]
    assert await live_rooms.reserve(redis, ROOM, "crashed", 1)
    assert not await live_rooms.reserve(redis, "XYZABC", "other", 1)
    assert 0 < await redis.ttl("room:" + ROOM) <= 30
    await redis.pexpire("room:" + ROOM, 1)
    await asyncio.sleep(0.02)
    assert await live_rooms.reserve(redis, ROOM, "new", 1)
    assert not await live_rooms.finish(redis, ROOM, "crashed", None)
    assert await live_rooms.finish(redis, ROOM, "new", None)
    assert await live_rooms.reserve(redis, "XYZABC", "other", 1)


async def test_deadline_survives_expired_claim_and_fences_old_versions(clients, monkeypatch):
    from types import SimpleNamespace
    from app.services import question_timers as timers

    clock = [100.0]
    monkeypatch.setattr(timers, "time", SimpleNamespace(time=lambda: clock[0]))
    redis = clients[0]
    room = dict(session_id=SESSION, status="IN_PROGRESS", question_phase="QUESTION", question_index=0)
    question = dict(question_id=11, question_number=1)
    await timers.arm(redis, ROOM, room, SESSION, question, 2)
    stale = room["timer"]
    await timers.arm(redis, ROOM, room, SESSION, question, 4)
    current = room["timer"]
    clock[0] = 104.0
    assert not await timers.claim(redis, ROOM, stale)
    # A killed worker left the room lock behind while processing overdue work.
    await redis.set(state._room_lock_key(ROOM), "dead", px=50)
    assert await redis.zscore(state.DEADLINES, ROOM) == 104
    assert sum(await asyncio.gather(*(timers.claim(c, ROOM, current) for c in clients))) == 1
    grace = (await state.get_room_state(redis, ROOM))["timer"]
    assert grace["deadline"] == 104.5 and not await timers.claim(redis, ROOM, grace)
    clock[0] = 104.51
    assert sum(await asyncio.gather(*(timers.claim(c, ROOM, grace) for c in clients))) == 1
    assert (await state.get_room_state(redis, ROOM))["question_locked"]
    assert await redis.zscore(state.DEADLINES, ROOM) is None
    room.update(question_index=1, question_locked=False)
    await timers.arm(redis, ROOM, room, SESSION, dict(question_id=12,question_number=2), 3)
    assert not await timers.claim(redis, ROOM, grace)
    assert not (await state.get_room_state(redis, ROOM))["question_locked"]
    await state.delete_room_state(redis, ROOM, SESSION)
    assert await redis.zscore(state.DEADLINES, ROOM) is None


async def test_crashed_host_is_pruned_after_worker_lease_expires(clients):
    redis = clients[0]
    await redis.sadd(state._hosts_key(SESSION), "remote:tab")
    await redis.set(state.worker_key("remote"), 1, px=100)
    assert await state.host_connected(redis, SESSION)
    await asyncio.sleep(0.12)
    assert not await state.host_connected(redis, SESSION)
    assert not await redis.smembers(state._hosts_key(SESSION))


async def test_bulk_player_read_skips_expired_players_and_orders_scores(clients):
    redis = clients[0]
    assert await state.get_all_players(redis, SESSION) == []
    for uid in ("a", "b", "gone"):
        await state.add_player(redis, SESSION, uid, uid, True)
    await redis.delete(state._player_key(SESSION, "gone"))
    await state.apply_scores(redis, SESSION, 7, {"b": (10, [])})
    players = await state.get_all_players(redis, SESSION)
    assert [p["user_id"] for p in players] == ["b", "a"]
