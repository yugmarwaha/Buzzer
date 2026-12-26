"""Check every room in the two 1,000-player builds and print independent medians."""

import json
from pathlib import Path
from statistics import median

ROOT = Path(__file__).resolve().parents[1] / "docs/benchmarks/speed"


def read_run(path: Path, seed: int) -> dict:
    run = json.loads(path.read_text())
    guests = run["guest_signin"]
    if not (
        run["seed"] == seed
        and guests["concurrency"] == "uncapped"
        and guests["statuses"] == {"200": 1000}
        and len(run["rooms"]) == len({room["room"] for room in run["rooms"]}) == 20
    ):
        raise ValueError(f"Unexpected workload in {path}")
    for row in [run, *run["rooms"]]:
        players = 1000 if row is run else 50
        if not (
            row["passed"]
            and not row["problems"]
            and not any(row["integrity"].values())
            and row["players"] == players
            and row["questions"] == 5
            and row["think_max_s"] == 0
            and row["answers_acknowledged"]
            == row["answers_sent"]
            == row["latency"]["answer_round_trip"]["count"]
            == players * 5
        ):
            raise ValueError(f"Failed integrity check in {path} for {row['room']}")
    latency = run["latency"]["answer_round_trip"]
    return {
        "Answer p50 (ms)": latency["p50_ms"],
        "Answer p95 (ms)": latency["p95_ms"],
        "Answer p99 (ms)": latency["p99_ms"],
        "Answers/s": run["answers_per_second"],
        "Results p95 (ms)": run["latency"]["results_fan_out"]["p95_ms"],
        "Guest sign-ins/s": guests["successful_per_second"],
        "Sign-in burst (s)": guests["wall_s"],
        "Full run (s)": run["total_wall_s"],
    }


def main():
    before, after = [
        [read_run(ROOT / f"{build}-{seed}.json", seed) for seed in range(1, 6)]
        for build in ("before", "after")
    ]
    print("| Metric | Before | After | Change |")
    print("| --- | ---: | ---: | ---: |")
    for metric in before[0]:
        old, new = [median(r[metric] for r in runs) for runs in (before, after)]
        print(f"| {metric} | {old:,} | {new:,} | {(new / old - 1):+.1%} |")

    print("\nSeparate four-worker verification (optimized build only)")
    four = [read_run(ROOT / f"four-{seed}.json", seed) for seed in range(1, 4)]
    for metric in four[0]:
        print(metric, median(row[metric] for row in four))


if __name__ == "__main__":
    main()
