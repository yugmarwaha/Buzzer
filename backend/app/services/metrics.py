"""Flush worker deltas together so instrumentation never blocks answers."""

import asyncio
from collections import Counter

import structlog

from .live_rooms import counts
from .state_service import WORKER_ID, worker_key

sockets: set[str] = set()
pending: Counter = Counter()
BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)


def answer(seconds: float) -> None:
    pending["count"] += 1
    pending["sum_us"] += round(seconds * 1e6)
    for limit in BUCKETS:
        if seconds <= limit:
            pending[str(limit)] += 1


async def publish(redis):
    while True:
        try:
            batch = pending.copy()
            pipe = redis.pipeline()
            for key, value in batch.items():
                if value:
                    pipe.hincrby("metrics:answers", key, value)
            pipe.set(worker_key(WORKER_ID), len(sockets), ex=6)
            pipe.sadd("metrics:workers", WORKER_ID)
            await pipe.execute()
            pending.subtract(batch)
        except Exception:
            structlog.get_logger().exception("metrics_flush_failed")
        await asyncio.sleep(1)


async def render(redis) -> str:
    rooms, seats = await counts(redis)
    connections = await redis.eval(
        """
local total = 0
for _, id in ipairs(redis.call('SMEMBERS', KEYS[1])) do
    local n = redis.call('GET', 'worker:' .. id .. ':connections')
    if n then total = total + tonumber(n)
    else redis.call('SREM', KEYS[1], id) end
end
return total
""",
        1,
        "metrics:workers",
    )
    data = Counter(
        {k: int(v) for k, v in (await redis.hgetall("metrics:answers")).items()}
    )
    lines = []
    for name, value in (
        ("active_rooms", rooms),
        ("occupied_seats", seats),
        ("connections", connections),
    ):
        lines.extend([f"# TYPE buzzer_{name} gauge", f"buzzer_{name} {value}"])
    lines.extend(
        ["# TYPE buzzer_errors_total counter", f"buzzer_errors_total {data['errors']}"]
    )
    name = "buzzer_answer_duration_seconds"
    lines.append(f"# TYPE {name} histogram")
    for limit in BUCKETS:
        lines.append(f'{name}_bucket{{le="{limit}"}} {data[str(limit)]}')
    lines.extend(
        [
            f'{name}_bucket{{le="+Inf"}} {data["count"]}',
            f"{name}_count {data['count']}",
            f"{name}_sum {data['sum_us'] / 1e6}",
        ]
    )
    return "\n".join(lines) + "\n"
