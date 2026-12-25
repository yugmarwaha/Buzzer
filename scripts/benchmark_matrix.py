"""Run the roadmap matrix on the isolated local Compose stack (Python 3.11+)."""

import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile

COMPOSE = [
    "docker",
    "compose",
    "-p",
    "buzzer_e2e",
    "-f",
    "docker-compose.loadtest.yml",
    "-f",
    "docker-compose.monitoring.yml",
]


def measure(path, workers, rooms, think, repeat):
    with tempfile.TemporaryFile(mode="w+") as stream:
        containers = subprocess.check_output(
            [*COMPOSE, "ps", "-q", "backend", "mysql", "redis"], text=True
        ).split()
        stats = subprocess.Popen(
            [
                "docker",
                "stats",
                "--no-trunc",
                "--format",
                "{{.Name}} {{.CPUPerc}} {{.MemUsage}}",
                *containers,
            ],
            stdout=stream,
        )
        try:
            subprocess.run(
                [
                    sys.executable,
                    "scripts/load_test.py",
                    "--base-url",
                    "http://127.0.0.1:8030",
                    "--stress-key",
                    "local-load-test",
                    *(
                        ["--per-room-signins"]
                        if os.getenv("PER_ROOM_SIGNINS") == "1"
                        else []
                    ),
                    "--rooms",
                    str(rooms),
                    "--players",
                    str(500 // rooms),
                    "--think-max",
                    str(think),
                    "--seed",
                    str(repeat),
                    "--json",
                    str(path),
                ],
                check=True,
            )
        finally:
            stats.terminate()
            stats.wait()
        stream.seek(0)
        samples = []
        for line in stream:
            # Streaming docker stats prefixes each refresh with a terminal clear.
            start = line.find("buzzer_e2e-")
            if start < 0:
                continue
            fields = line[start:].split()
            if len(fields) >= 3 and fields[0].startswith("buzzer_e2e-"):
                samples.append(
                    [fields[0].split("-")[1], float(fields[1].rstrip("%")), fields[2]]
                )
        report = json.loads(path.read_text())
        assert {s[0] for s in samples} == {"backend", "mysql", "redis"}, samples[:3]
        report.update(
            workers=workers,
            per_room_signins=os.getenv("PER_ROOM_SIGNINS") == "1",
            server_samples=samples,
            base_commit=subprocess.check_output(
                ["git", "rev-parse", "HEAD"], text=True
            ).strip(),
            machine=platform.machine(),
            python=platform.python_version(),
        )
        path.write_text(json.dumps(report, indent=2) + "\n")


def main():
    directory = Path(os.environ.get("BENCHMARK_DIR", "data/benchmarks"))
    directory.mkdir(parents=True, exist_ok=True)
    for workers in (4, 1):
        subprocess.run(
            [*COMPOSE, "up", "-d", "--build", "--wait"],
            env={
                **os.environ,
                "WORKERS": str(workers),
                "LOAD_PORT": "8030",
                "LOAD_MAX_ROOMS": "50",
            },
            check=True,
        )
        for repeat in (1, 2, 3):
            for think in (0, 3):
                for rooms in (1, 5, 10):
                    path = directory / f"w{workers}-r{rooms}-t{think}-{repeat}.json"
                    print(path, flush=True)
                    if path.exists() and json.loads(path.read_text()).get(
                        "server_samples"
                    ):
                        continue
                    measure(path, workers, rooms, think, repeat)


if __name__ == "__main__":
    main()
