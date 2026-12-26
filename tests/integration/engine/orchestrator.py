"""Drive real host and player sockets through a complete game."""

from __future__ import annotations

import asyncio

from .scoring import GameScenario
from .socket_client import TestSocketClient

_EVENT_TIMEOUT = 15.0


async def run_game(
    base_url: str,
    host_token: str,
    player_tokens: list[str],
    room_code: str,
    scenario: GameScenario,
) -> list[dict]:
    host = TestSocketClient(base_url, host_token, "host")
    players = [
        TestSocketClient(base_url, token, f"player_{i}")
        for i, token in enumerate(player_tokens)
    ]
    scripts = list(zip(players, scenario.player_scripts, strict=True))
    active = []

    async def join_players(completed: int, previous_id: int | None = None):
        for player, script in scripts:
            if script.join_after_questions != completed:
                continue
            await player.connect()
            await player.emit("join_room", {"room_code": room_code, "role": "PLAYER"})
            sync = await player.wait_for("sync_state", _EVENT_TIMEOUT)
            if previous_id is not None:
                assert sync["questionPhase"] == "RESULTS"
                assert sync["questionResults"]["questionId"] == previous_id
                assert sync["yourAnswer"] is None and sync["yourScore"] == 0
            active.append(player)

    async def receive(event: str):
        return await asyncio.gather(
            *(p.wait_for(event, _EVENT_TIMEOUT) for p in active)
        )

    try:
        await host.connect()
        await host.emit("join_room", {"room_code": room_code, "role": "HOST"})
        assert (await host.wait_for("sync_state", _EVENT_TIMEOUT))["status"] == "LOBBY"
        await join_players(0)
        for index, spec in enumerate(scenario.questions):
            await host.emit("host_advance", {})
            question = await host.wait_for("new_question", _EVENT_TIMEOUT)
            qid = question["questionId"]
            assert question["prompt"] == spec.prompt
            for payload in await receive("new_question"):
                assert payload["questionId"] == qid

            submitted = []
            for i, (player, script) in enumerate(scripts):
                response = script.responses[index]
                if response is None:
                    continue
                assert player in active
                await player.emit(
                    "submit_answer",
                    {
                        "question_id": qid,
                        "answer_data": response,
                        "answer_time_ms": 250 + i * 50,
                    },
                )
                submitted.append(player)
            for player in submitted:
                ack = await player.wait_for("answer_received", _EVENT_TIMEOUT)
                assert ack["questionId"] == qid and not ack.get("alreadyAnswered")

            if scenario.uses_timer_expiry:
                assert question["timeLimitSeconds"] == spec.time_limit_seconds
                ended = await host.wait_for(
                    "answer_phase_ended", spec.time_limit_seconds + 5
                )
                assert ended["questionId"] == qid and not ended.get("allAnswered")
                assert ended["answeredCount"] == len(submitted)
                assert ended["totalPlayers"] == len(active)
                locked = await host.wait_for("question_locked", 5)
                assert locked["questionId"] == qid and locked["remainingSeconds"] == 0

            await host.emit("host_advance", {})
            results = await host.wait_for("question_results", _EVENT_TIMEOUT)
            assert results["questionId"] == qid
            assert results["totalAnswered"] == len(submitted)
            assert results["totalPlayers"] == len(active)
            for payload in await receive("question_results"):
                assert payload["questionId"] == qid
            await join_players(index + 1, qid)

        await host.emit("host_advance", {})
        await host.wait_for("game_over", _EVENT_TIMEOUT)
        # The caller expects script order even when a player joins late.
        return list(
            await asyncio.gather(
                *(p.wait_for("game_over", _EVENT_TIMEOUT) for p in players)
            )
        )
    finally:
        await asyncio.gather(
            *(c.disconnect() for c in [host, *players]), return_exceptions=True
        )
