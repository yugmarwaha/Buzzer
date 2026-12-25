"""Exercise the load oracle without needing a live stack."""

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec = importlib.util.spec_from_file_location(
    "load_test", Path(__file__).parents[2] / "scripts" / "load_test.py"
)
driver = importlib.util.module_from_spec(spec)
spec.loader.exec_module(driver)


@pytest.mark.parametrize(
    "fault", ["duplicate_acks", "cross_room_events", "score_mismatches", None]
)
async def test_load_oracle(fault, monkeypatch):
    async def setup(args, http):
        return {"room_code": "ABCDEF", "host_token": "host", "ids": [7]}

    async def guests(*args):
        return ["guest"]

    class Client(driver.Client):
        async def connect(self):
            pass

        async def wait(self, event, timeout=1):
            data = {
                "sync_state": {},
                "new_question": {"questionId": 7},
                "answer_status": {"questionId": 7, "answeredCount": 1},
                "question_results": {
                    "questionId": 7,
                    "totalAnswered": 1,
                    "yourPoints": 1000,
                },
                "game_over": {
                    "yourFinalScore": 1000,
                    "questionSummary": [
                        {
                            "questionId": 7,
                            "playerAnswer": {
                                "selectedIndex": 0 if fault == "score_mismatches" else 1
                            },
                            "pointsAwarded": 1000,
                        }
                    ],
                },
            }
            return driver.time.perf_counter(), data[event]

        async def wait_or_error(self, event, timeout=1):
            if event == "sync_state":
                return event, await self.wait(event)
            data = {"questionId": 7, "pointsAwarded": 1000}
            await self._handler(event)(data)
            if fault == "duplicate_acks":
                await self._handler(event)(data)
            if fault == "cross_room_events":
                await self._handler("question_results")({"questionId": 8})
            return event, await self.queues[event].get()

    async def emit(*args):
        await asyncio.sleep(0)

    monkeypatch.setattr(driver.socketio.AsyncClient, "emit", emit)
    monkeypatch.setattr(driver, "Client", Client)
    monkeypatch.setattr(driver, "_setup", setup)
    monkeypatch.setattr(driver, "_guest_tokens", guests)
    args = SimpleNamespace(
        base_url="http://localhost",
        stress_key="",
        players=1,
        over=0,
        questions=1,
        think_max=0,
        accuracy=1,
        concurrency=1,
        seed=1,
    )
    report = await driver.run(args)
    assert report["passed"] == (fault is None)
    if fault:
        assert report["integrity"][fault] == 1


async def test_uncapped_guest_burst_starts_every_request_and_reports_failures():
    args = SimpleNamespace(concurrency=0, stress_key="test")
    observations = []
    started = 0
    released = asyncio.Event()

    class Server:
        async def post(self, *args, **kwargs):
            nonlocal started
            started += 1
            number = started
            if started == 125:
                released.set()
            await asyncio.wait_for(released.wait(), 2)
            return SimpleNamespace(status_code=500 if number==1 else 200,
                                   json=lambda: {"access_token": str(number)})

    tokens = await driver._guest_tokens(args, Server(), "ABCDEF", 125, None, observations)
    assert len(tokens) == 125 and tokens.count("") == 1
    assert sum(status == "500" for status, _ in observations) == 1
