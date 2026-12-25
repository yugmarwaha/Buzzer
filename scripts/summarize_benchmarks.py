"""Audit the complete matrix and print the Markdown summary from the raw runs."""

from itertools import product
import json
import os
from pathlib import Path
from statistics import median


def audit(report, workers, rooms):
    assert report["passed"] and report["workers"] == workers
    assert len(report["rooms"]) == len({r["room"] for r in report["rooms"]}) == rooms
    assert {s[0] for s in report["server_samples"]} == {"backend", "mysql", "redis"}
    for row in [report, *report["rooms"]]:
        assert row["players"] == (500 if row is report else 500 // rooms)
        assert row["answers_sent"] == row["answers_acknowledged"] == row["players"] * 5
        assert row["passed"] and not any(row["integrity"].values())
        assert row["latency"]["answer_round_trip"]["count"] == row["answers_sent"]
    assert report["slowest_room"] == max(report["rooms"], key=p95)["room"]


def p95(row):
    return row["latency"]["answer_round_trip"]["p95_ms"]


def main():
    root = Path(os.environ.get("BENCHMARK_DIR", "docs/benchmarks"))
    print(
        "|Workers|Rooms × seats|Pattern|p95 ms|p99 ms|Answers/s|Worst room p95 ms|Client CPU %|Median backend CPU %|"
    )
    print("|---:|---:|---|---:|---:|---:|---:|---:|---:|")
    for workers, think, rooms in product((4, 1), (0, 3), (1, 5, 10)):
        runs = []
        for i in (1, 2, 3):
            path = root / f"w{workers}-r{rooms}-t{think}-{i}.json"
            row = json.loads(path.read_text())
            audit(row, workers, rooms)
            assert row["think_max_s"] == think and row["seed"] == i
            runs.append(row)
        worst = max((r for row in runs for r in row["rooms"]), key=p95)
        print(
            "|",
            workers,
            "|",
            f"{rooms} × {500 // rooms}",
            "|",
            "spread" if think else "burst",
            "|",
            median(map(p95, runs)),
            "|",
            median(r["latency"]["answer_round_trip"]["p99_ms"] for r in runs),
            "|",
            median(r["answers_per_second"] for r in runs),
            "|",
            worst["room"],
            p95(worst),
            "|",
            median(r["client_cpu_percent"] for r in runs),
            "|",
            round(
                median(
                    cpu
                    for r in runs
                    for service, cpu, _ in r["server_samples"]
                    if service == "backend"
                ),
                1,
            ),
            "|",
        )


if __name__ == "__main__":
    main()
