"""Run against a clean local monitoring stack with LOAD_MAX_ROOMS=2."""

import asyncio
from types import SimpleNamespace

import httpx

from load_test import Client, _guest_tokens, _setup, run


async def check():
    args = SimpleNamespace(
        base_url="http://127.0.0.1:8030",
        stress_key="local-load-test",
        players=5,
        questions=1,
        seed=1,
        over=0,
        concurrency=10,
        think_max=0,
        accuracy=1,
    )
    async with httpx.AsyncClient(base_url=args.base_url) as http:
        initial = (await http.get("/api/metrics")).text

        def baseline(name):
            return next(
                float(line.split()[1])
                for line in initial.splitlines()
                if line.startswith("buzzer_" + name + " ")
            )

        await asyncio.sleep(3)
        assert (await run(args))["passed"]
        first, second = await _setup(args, http), await _setup(args, http)
        headers = {"Authorization": "Bearer " + first["host_token"]}

        async def end(code):
            info = await http.get("/api/game/rooms/" + code, headers=headers)
            res = await http.delete(
                "/api/game/sessions/" + info.json()["session_id"], headers=headers
            )
            res.raise_for_status()

        await end(second["room_code"])

        async def create(room):
            return await http.post(
                "/api/game/rooms", headers=headers, json={"game_id": room["game_id"]}
            )

        race = await asyncio.gather(create(first), create(second))
        assert sorted(r.status_code for r in race) == [201, 409], race
        code = next(r.json()["room_code"] for r in race if r.is_success)
        clients = []

        async def join(room, token):
            c = Client(args.base_url, token, args.stress_key, "guest")
            await c.connect()
            await c.sio.emit("join_room", {"role": "PLAYER", "room_code": room})
            await c.wait("sync_state")
            clients.append(c)

        for room, n in [(first["room_code"], 3), (code, 5)]:
            tokens = await _guest_tokens(args, http, room, n)
            for token in tokens:
                await join(room, token)

        async def counts():
            health = (await http.get("/api/health")).json()
            assert (health["activeRooms"], health["activePlayers"]) == (2, 8), health

        await counts()
        await clients.pop().close()
        await join(code, tokens[-1])
        await counts()
        assert "activeRooms" not in (await http.get("/api/health?details=false")).json()
        await asyncio.sleep(4)
        grafana = "http://127.0.0.1:3003/api/"
        dashboard = (await http.get(grafana + "dashboards/uid/buzzer")).json()[
            "dashboard"
        ]
        assert len(dashboard["panels"]) == 6

        async def query(expr):
            response = await http.get(
                grafana + "datasources/proxy/uid/buzzer/api/v1/query",
                params={"query": expr},
            )
            response.raise_for_status()
            return float(response.json()["data"]["result"][0]["value"][1])

        for metric, expected in [
            ("active_rooms", 2),
            ("occupied_seats", 8),
            ("connections", 8),
        ]:
            assert await query("buzzer_" + metric) == expected, metric
        assert (
            await query("buzzer_answer_duration_seconds_count")
            == baseline("answer_duration_seconds_count") + 5
        )
        assert await query("buzzer_answer_duration_seconds_sum") > baseline(
            "answer_duration_seconds_sum"
        )
        assert await query("buzzer_errors_total") > baseline("errors_total")
        for panel in dashboard["panels"]:
            assert await query(panel["targets"][0]["expr"]) > 0, panel["title"]
        await asyncio.gather(*(c.close() for c in clients))
        await end(code)
        await end(first["room_code"])
        assert (await http.get("/api/health")).json()["activeRooms"] == 0
        print(
            "PASS · capacity race, reconnect, room and seat totals, Grafana and Prometheus"
        )


if __name__ == "__main__":
    asyncio.run(check())
