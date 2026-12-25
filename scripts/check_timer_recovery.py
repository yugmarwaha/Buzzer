"""Failure test for the dedicated buzzer_failure Compose project only."""

import asyncio
import json
import subprocess
import time
from types import SimpleNamespace

import httpx

from load_test import Client, _guest_tokens, _setup

COMPOSE = [
    "docker",
    "compose",
    "-p",
    "buzzer_failure",
    "-f",
    "docker-compose.loadtest.yml",
]


def execute(*args):
    return subprocess.check_output([*COMPOSE, "exec", "-T", *args], text=True).strip()


async def check():
    args = SimpleNamespace(
        base_url="http://127.0.0.1:8031",
        players=2,
        questions=3,
        concurrency=2,
        stress_key="local-load-test",
        time_limit=5,
    )
    async with httpx.AsyncClient(base_url=args.base_url) as http:
        setup = await _setup(args, http)
        code = setup["room_code"]
        guest = (await _guest_tokens(args, http, code, 1))[0]

    def state():
        room = json.loads(execute("redis", "redis-cli", "GET", "room:" + code))
        assert room["session_id"] == setup["session_id"]
        return room

    clients = []

    async def join(role):
        c = Client(
            args.base_url,
            setup["host_token"] if role == "HOST" else guest,
            args.stress_key,
            role,
        )
        c.allowed = set(setup["ids"])
        clients.append(c)
        for name in ("answer_phase_ended", "question_locked", "question_unlocked"):
            c.queues[name] = asyncio.Queue()
            c.sio.on(name, c._handler(name))
        await c.connect()
        await c.sio.emit("join_room", dict(room_code=code, role=role))
        _, sync = await c.wait("sync_state", 5)
        return c, sync

    host, _ = await join("HOST")
    player, _ = await join("PLAYER")
    first, second, third = setup["ids"]
    try:
        await host.sio.emit("host_advance", {})
        await player.wait("new_question", 5)
        before = state()["timer"]
        await host.sio.emit("host_lock_question", {})
        _, paused = await player.wait("question_locked", 5)
        assert "timer" not in state()
        await asyncio.sleep(5.1)
        assert not host.received["answer_phase_ended", first]
        await host.sio.emit("host_lock_question", {})
        _, resumed = await player.wait("question_unlocked", 5)
        assert resumed["remainingSeconds"] == paused["remainingSeconds"]
        assert state()["timer"]["version"] != before["version"]
        await host.close()
        await player.wait("question_locked", 5)
        host, sync = await join("HOST")
        await player.wait("question_unlocked", 5)
        assert not sync["questionLocked"]
        timer = state()["timer"]
        pid = timer["scheduled_by"]
        # The target can only be a multiprocessing child inside our test backend.
        execute(
            "backend",
            "python",
            "-c",
            """
import os,sys,signal
from pathlib import Path
pid=int(sys.argv[1])
if pid<=1 or b'spawn_main' not in Path(f'/proc/{pid}/cmdline').read_bytes():
    raise RuntimeError('Expected a Uvicorn worker')
os.kill(pid,signal.SIGKILL)
""",
            str(pid),
        )
        await asyncio.sleep(0.3)
        assert not host.sio.connected
        host, sync = await join("HOST")
        assert (
            not sync["questionLocked"]
            and sync["currentQuestion"]["questionId"] == first
        )
        _, ended = await host.wait("answer_phase_ended", 8)
        assert ended["questionId"] == first
        _, locked = await host.wait("question_locked", 4)
        delay = time.time() - timer["deadline"]
        assert 0.48 <= delay < 2.5, delay
        assert locked["questionId"] == first and locked["remainingSeconds"] == 0
        recovered = state()
        assert recovered["question_locked"] and "timer" not in recovered
        await player.close()
        player, sync = await join("PLAYER")
        assert (
            sync["questionLocked"] and sync["currentQuestion"]["question_id"] == first
        )
        await player.wait("new_question", 5)
        await player.sio.emit(
            "submit_answer", dict(question_id=first, answer_data={"selectedIndex": 1})
        )
        _, error = await player.wait("error", 3)
        assert "locked" in error["message"].lower()
        await host.sio.emit("host_advance", {})
        await player.wait("question_results", 5)
        await host.sio.emit("host_advance", {})
        await player.wait("new_question", 5)
        stale = state()["timer"]
        await asyncio.sleep(1.3)
        assert (
            host.received["answer_phase_ended", first]
            == host.received["question_locked", first]
            == 1
        )
        # The crashed worker's old socket must not hide a future host disconnect.
        await host.close()
        await player.wait("question_locked", 3)
        host, sync = await join("HOST")
        await player.wait("question_unlocked", 3)
        assert not sync["questionLocked"]
        await host.sio.emit("host_advance", {})
        await player.wait("question_results", 5)
        await host.sio.emit("host_advance", {})
        await player.wait("new_question", 5)
        await asyncio.sleep(max(0, stale["deadline"] + 0.7 - time.time()))
        assert not state()["question_locked"]
        assert not host.received["answer_phase_ended", second]
        await player.sio.emit(
            "submit_answer", dict(question_id=third, answer_data={"selectedIndex": 1})
        )
        await player.wait("answer_received", 3)
        await host.wait("answer_phase_ended", 3)
        assert "timer" not in state()
        await host.sio.emit("host_advance", {})
        await player.wait("question_results", 5)
        await host.sio.emit("host_advance", {})
        _, over = await player.wait("game_over", 5)
        assert over["yourFinalScore"] == 1000 and state()["status"] == "COMPLETED"
        print(
            f"PASS {code}: killed worker {pid}, one lock {delay * 1000:.0f} ms after deadline including 500 ms grace, paused/resumed, rejoined, rejected late answer, stale timer ignored, score 1000"
        )
    finally:
        await asyncio.gather(*(c.close() for c in clients))


if __name__ == "__main__":
    asyncio.run(check())
