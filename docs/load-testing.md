# Load testing

`scripts/load_test.py` plays simultaneous games with N simulated players per room and reports latency
percentiles. It also checks that nothing was lost. Read `docs/realtime.md` first for the events
it measures.

## How to run it

```bash
# Isolated stack: production mode, its own database, WORKERS backend processes
WORKERS=4 docker compose -f docker-compose.loadtest.yml up -d --build --wait

python scripts/load_test.py --base-url http://localhost:8020 \
    --stress-key local-load-test --players 500 --over 50

docker compose -f docker-compose.loadtest.yml down -v
```

It also runs against the dev stack (`--base-url http://localhost:8000`, no `--stress-key`), but
dev mode logs every SQL statement and runs one process, so use the isolated stack for numbers.

Options include `--rooms R` (default 1), `--players N` per room (also the quiz's `max_players`), `--over K` (K more joins than the limit,
which must all be refused), `--questions Q`, `--think-max S` (each player waits 0..S seconds
before it answers; `0` makes every player answer at the same instant), `--json FILE`.

## What it measures

| Metric | From | To |
|---|---|---|
| `join` | player sends `join_room` | player gets `sync_state` |
| `question_fan_out` | host sends `host_advance` | each player gets `new_question` |
| `answer_round_trip` | player sends `submit_answer` | player gets `answer_received` (after the MySQL commit) |
| `results_fan_out` | host sends `host_advance` | each player gets `question_results` |

All clients run in one Python process on the same machine as the server. The numbers include
the client's own event-loop time and no real network, so compare runs with each other; do not
read them as internet latency.

## What it checks

A run passes only if all of these hold:

- Every answer got exactly one `answer_received`, with the points the test expected.
- The host's live counter reached the number of players on every question.
- The player’s final score matches the simulated choices. Each MySQL recap contains the expected question IDs, answers and total points.
- Question IDs on incoming events and final recaps belong to the receiving room.
- Exactly `--over` joins were refused with "This room is full".
- No client received an `error` event.

## Follow-up burst comparison · December 25, 2026

The goal was a further 10× improvement at 1,000 players. The five-run medians
show a 1.80× speedup at p50, 1.12× at p95 and 1.35× the answer throughput.
Full run time improved by 1.4%. These local tests do not establish a 10× gain.

| Metric | Before | After | Change |
| --- | ---: | ---: | ---: |
| Answer p50 (ms) | 282.9 | 157.0 | -44.5% |
| Answer p95 (ms) | 414.6 | 370.2 | -10.7% |
| Answer p99 (ms) | 442.3 | 388.5 | -12.2% |
| Answers/s | 1,536.1 | 2,070.1 | +34.8% |
| Results p95 (ms) | 647.0 | 519.6 | -19.7% |
| Guest sign-ins/s | 121.8 | 126.2 | +3.6% |
| Sign-in burst (s) | 8.213 | 7.925 | -3.5% |
| Full run (s) | 23.82 | 23.48 | -1.4% |

The [raw reports](benchmarks/speed/) compare `bec8488` with `76db315` on
one worker. Both builds already batch answer writes. Use the command in the
next section with seeds 1–5 on each revision. We ran seeds 1–3 on the baseline
then the optimized build, and seeds 4–5 in reverse build order. The driver,
isolated MySQL and Redis, OrbStack settings, and WebSocket transport stayed
the same. All 10,000 sign-ins succeeded. All 50,000 answers passed the host
counter, acknowledgement, room isolation, final score and stored answer checks.

Run `python scripts/compare_bursts.py` from the project root to audit all
200 room reports and regenerate the table. Compare the median of each metric
using (after ÷ before − 1) × 100. Per-run p95 was 335.2–629.1 ms before and
345.6–660.7 ms after. These ranges overlap. Setup, sign-in, socket joins and
results all contribute to total time. The answer rate covers only the five
answer windows.

### Implementation and trial runs

| Change | Commit | Where to start |
| --- | --- | --- |
| Read room state and the active question together. Fetch player records in one Redis call. | `9f01dad` | `state_service.py` |
| Encode identical private replies once and send a single host counter per batch. | `7a9d685` | `gateway.py` and `test_answer_races.py` |
| Insert new guests together. On conflicts, check each existing account’s role separately. | `03bb09b` | `auth_service.py` and `test_auth.py` |
| Move guest token signing off the event loop that handles live games. | `333bd41` | `backend/app/routers/auth.py` |
| Load the question snapshot and scores once per room to build private end-of-game recaps. | `76db315` | `game_service.py` and `test_scoring_rules.py` |

Exploratory runs are separate from the comparison. `grouped-1.json` recorded
87 guest connection errors before gameplay. The unchanged retry
(`retry-1.json`) passed. `guest-1.json` and `signing-1.json` tested guest
inserts and signing sequentially. Neither trial transport replaced the default.
`ws-1.json` used wsproto with the grouped replies. `sans-1.json` used
websockets-sansio after the signing change. Each is one observation and
cannot isolate the effect of an individual change.

### Four-worker check

Three additional uncapped runs of the optimized build used the monitored
Compose stack with four workers on port 8030 (seeds 1–3, `four-*.json`).
All 15,000 answers passed. Median p50 was 85.3 ms, p95 was 223.2 ms,
p99 was 245.2 ms and throughput was 2,605.2 answers/s. Median sign-in
throughput was 162.5 guests/s. There is no matched four-worker baseline
in this comparison. These measurements are excluded from the table.

## Answer latency at 1,000 players · December 25, 2026

One worker, 20 rooms × 50 simulated players, five synchronized rounds, no
think time or driver concurrency cap. Both builds included the guest sign-in
fix. The driver and isolated OrbStack Compose project were unchanged. The
runs used seeds 1, 2 and 3 before the backend change and then again after it.

| Metric | Before | After | Change |
| --- | ---: | ---: | ---: |
| p50 answer latency | 2,497.6 ms | 329.9 ms | 86.8% lower |
| p95 answer latency | 6,884.6 ms | 476.6 ms | 93.1% lower |
| p99 answer latency | 7,475.4 ms | 528.7 ms | 92.9% lower |
| Answers per second | 176.1 | 1,171.0 | 6.65× |
| Acknowledged answers across three runs | 15,000/15,000 | 15,000/15,000 | 100% on both builds |

The driver timed each submission from the client’s Socket.IO send to receipt of the acknowledgement after MySQL committed. For p95, it sorted 5,000 times per run and took the 4,750th. The table uses the median of three runs per metric. The p95 values were 6,884.6, 3,004.5 and 9,219.0 ms before, then 456.6, 476.6 and 581.0 ms after.

- Latency reduction = (before − after) ÷ before × 100. For p95, (6,884.6 − 476.6) ÷ 6,884.6 × 100 = 93.1%.
- Throughput = 5,000 acknowledgements ÷ the sum of five round durations. Each duration spans the earliest room starting to wait for the question through the last room finishing its answers. The throughput ratio is 1,171.0 ÷ 176.1 ≈ 6.65×.
- All six runs passed with zero missing or duplicate acknowledgements, cross-room events or score mismatches.

The previous backend read the question and committed once per submission.
Each worker now collects up to 64 submissions per room, session and question
over 8 ms, validates them individually, pipelines duplicate claims, inserts
the rows together and applies score changes in Redis with Lua. Successful
replies go to local sockets after commit. The optimized backend logged 311
successful batches for 15,000 answers. This saves database round trips
during bursts at the cost of a short wait for isolated answers.

[Raw reports](benchmarks/answers/) contain the six runs and a separate
[four-worker check](benchmarks/answers/four-workers.json) that passed
5,000/5,000 answers at 541 ms p95 and 688.7 answers/s. This single check
used the monitored stack. The comparison above excludes it. Local timings
vary with laptop load and do not predict production capacity.

Run this once on each build, changing the output prefix to keep both sets.

```sh
WORKERS=1 LOAD_PORT=8035 docker compose -p buzzer_answers -f docker-compose.loadtest.yml up -d --build --wait
for seed in 1 2 3; do
  python scripts/load_test.py --base-url http://127.0.0.1:8035 --stress-key local-load-test \
    --rooms 20 --players 50 --concurrency 0 --think-max 0 --seed "$seed" --json "after-$seed.json"
done
```

## Guest sign-in before and after · December 25, 2026

A single production-mode FastAPI worker served fresh guest identities on the
isolated OrbStack stack. The local stress key bypassed the shared IP rate
limit on both builds. We kept SQLAlchemy’s 5 pooled connections, 10 overflow
connections and 30-second checkout timeout. No retries. Each guest got a
distinct access and refresh token. Previously the JWT library parsed the same
RSA private key twice per sign-in on the event loop. The backend now caches
one parsed signing key per worker and replaces it when the PEM changes.
RS256, claims, expiry and verification are unchanged.

| Guest burst | Before | After |
|---|---:|---:|
| 500 guests, median time to receive all responses | 26.291 s | 6.937 s |
| 500 guests, median request p95 | 25.282 s | 6.901 s |
| 500 guests, median successful sign-ins/s | 19.0 | 72.1 |
| 1,000 guests, successful sign-ins | 444 | 1,000 |
| 1,000 guests, HTTP 500 responses | 556 | 0 |
| 1,000 guests, time to receive all responses | 37.239 s | 8.194 s |

[Raw results](benchmarks/guest/) include three runs per build at 10 × 50
and one per build at 20 × 50. The 500-guest runs all passed. Burst time
ranged from 25.597–31.380 seconds before and 5.746–15.515 after. Each burst
starts after quiz setup, ends at the last HTTP response and excludes socket
joins. The 1,000-guest baseline hit database pool timeouts and stopped before
gameplay. After the change all 1,000 guests joined, played five questions
and received 5,000 acknowledgements with correct final scores. Burst answer
latency was still high at 6.46 s p95. The local results measure this workload, not production capacity.

```sh
WORKERS=1 LOAD_PORT=8034 docker compose -p buzzer_guest -f docker-compose.loadtest.yml up -d --build --wait
python scripts/load_test.py --base-url http://127.0.0.1:8034 --stress-key local-load-test \
  --rooms 10 --players 50 --concurrency 0 --think-max 0 --json guests.json
```

Use `--rooms 20` for 1,000 guests. The default `--concurrency 0` removes
the sign-in semaphore, HTTP connection cap and socket join semaphore.
A positive value restores a shared cap. Use `--per-room-signins` for the
historical 25-per-room login setting. The earlier matrix below predates this
change.

## Concurrent classrooms

Run from the root with Python 3.11+, the integration dependencies and OrbStack.
Use a separate project for this matrix. The script manages `buzzer_e2e`, including
changing its worker count. It needs the default local stress key and free ports
8030, 3003 and 9090. Pick a new directory for each experiment. Rerunning with
the same path resumes completed samples.

```sh
export BENCHMARK_DIR=data/classrooms-1
python scripts/benchmark_matrix.py
python scripts/summarize_benchmarks.py
```

For a single case on that stack, run
`python scripts/load_test.py --base-url http://127.0.0.1:8030 --stress-key local-load-test --rooms 10 --players 50 --think-max 0 --json run.json`.
Quiz creation is sequential because parallel admin question inserts hit a MySQL
deadlock (1213) during setup. Each room has an independent host socket, unique
questions, guests and a seeded answer sequence. Hosts wait at a barrier before
each question. Throughput uses the first room's start through the last room's
acknowledgements per round, including fan-out and think time. Aggregate latency
uses pooled samples. The slowest room is selected by answer p95.

## Measured classroom runs

Local OrbStack simulation on Apple M4, 24 GiB host, 10 Docker CPUs and 12.6 GB
Docker memory, Python 3.13.3 client, 3.12 backend, MySQL 8 and Redis 7.
Base commit `f25630ac9e9c414b9663be7960d39656612674d8` plus uncommitted
observability and load-driver changes, before the timer migration.
See [raw JSON](benchmarks/) for per-room p95, p99, throughput, integrity
counters, and Docker samples (service, CPU %, memory). Each row uses three
five-question runs with seeds 1–3. Latency, throughput and client CPU are
medians of the three runs. Worst room shows the highest room p95 across all
three. Backend CPU is the median of Docker samples including setup, with 100%
representing one core. Occasional Docker spikes exceeded the host's CPU count,
so instantaneous peaks are unreliable.

|Workers|Rooms × seats|Pattern|p95 ms|p99 ms|Answers/s|Worst room p95 ms|Client CPU %|Median backend CPU %|
|---:|---:|---|---:|---:|---:|---:|---:|---:|
| 4 | 1 × 500 | burst | 582.2 | 637.2 | 753.1 | SMDUCB 611.9 | 21.6 | 438.1 |
| 4 | 5 × 100 | burst | 587.9 | 665.1 | 698.5 | 8JE9KY 707.7 | 20.7 | 450.1 |
| 4 | 10 × 50 | burst | 933.9 | 1137.0 | 459.4 | VXJ59K 1486.5 | 18.5 | 329.8 |
| 4 | 1 × 500 | spread | 92.6 | 291.5 | 163.8 | 36Y8K3 480.9 | 16.0 | 217.4 |
| 4 | 5 × 100 | spread | 12.2 | 17.0 | 164.6 | PNGTET 337.7 | 13.5 | 339.2 |
| 4 | 10 × 50 | spread | 11.5 | 18.0 | 164.6 | NUEKH5 14.0 | 13.2 | 99.7 |
| 1 | 1 × 500 | burst | 1221.9 | 1390.3 | 398.4 | YA6DV2 1493.2 | 8.3 | 121.2 |
| 1 | 5 × 100 | burst | 1341.2 | 1449.6 | 344.0 | 8Y4HEY 4348.7 | 8.2 | 119.8 |
| 1 | 10 × 50 | burst | 1123.2 | 1207.5 | 395.1 | JTYGTJ 2138.8 | 8.8 | 118.7 |
| 1 | 1 × 500 | spread | 12.9 | 32.5 | 165.3 | TPDSDB 254.4 | 8.4 | 118.2 |
| 1 | 5 × 100 | spread | 12.3 | 33.8 | 164.0 | WQ9NZX 96.0 | 8.1 | 116.8 |
| 1 | 10 × 50 | spread | 577.1 | 636.5 | 157.1 | 8FREXA 680.9 | 8.9 | 115.3 |

The 36 completed runs verified 90,000 answers and 18,000 player scores.
No missing or duplicate acknowledgements, score discrepancies or foreign
question events were detected. The pilot files have incomplete resource samples
and are excluded.

**Before and after.** In three [baseline runs](benchmarks/before-1.json) with
the original backend and driver (one room, four workers, burst), median p95
was 692.5 ms and throughput was 635.1 answers/s. After monitoring and driver
changes these were 582.2 ms and 753.1/s. The ranges overlap, the clients changed,
and local resource contention varied. This does not establish a speedup.

**Limits.** With one room, four workers nearly doubled burst throughput over
one worker. At ten rooms the advantage narrowed to 459.4 vs 395.1/s. The
slowest single-worker room reached 4.35 seconds p95. Spread throughput is
limited by the simulated think time. These runs establish no 50-room capacity.

**Setup failures.** Originally each room could sign in 25 guests at once.
Two attempts at the last one-worker, ten-room spread run stopped before play
with HTTP 500 at guest login. SQLAlchemy exhausted its 5+10 connections with
a 30-second wait. The [two previous completed runs](benchmarks/per-room-signins/)
remain separate. All three repeats for that row were rerun using the new global
limit of 25 across rooms. The other rows used the original sign-in setting
(`PER_ROOM_SIGNINS=1` for the matrix, `--per-room-signins` for one case).
WebSocket joins used a global limit of 25 throughout. Sign-in is outside
the answer window but affects whole-run CPU.

**Final build check.** After adding Redis timers, a separate [four-worker
10 × 50 burst](benchmarks/combined-10x50.json) verified 2,500/2,500 answers.
It measured 1,302.4 ms p95, 1,499.9 ms p99 and 300.1 answers/s. This single
run was slower than the earlier median and used the shared sign-in cap.
It is excluded from the matrix and cannot isolate the cost of the timer change.

## Earlier single-room results

Apple M4, Docker with 10 CPUs and 12 GB, MySQL 8.0, Redis 7.0, Python 3.12. One room, 5
multiple-choice questions, 10% extra joins over the limit. Every run passed.
Latency is `answer_round_trip` in milliseconds.

**Spread answers** (`--think-max 3`, players answer within 3 seconds):

| Workers | Players | Answers recorded | p50 | p95 | p99 | Answers/s | Joins refused |
|---|---|---|---|---|---|---|---|
| 1 | 250 | 1,250 / 1,250 | 8.0 | 13.3 | 23.3 | 83 | 25 / 25 |
| 1 | 500 | 2,500 / 2,500 | 6.9 | 11.4 | 14.9 | 166 | 50 / 50 |
| 4 | 250 | 1,250 / 1,250 | 8.0 | 12.2 | 16.8 | 83 | 25 / 25 |
| 4 | 500 | 2,500 / 2,500 | 6.9 | 10.7 | 13.4 | 166 | 50 / 50 |

Here the answer rate is set by the players, not the server, so more workers change little.

**Burst** (`--think-max 0`, every player answers at the same instant):

| Workers | Players | Answers recorded | p50 | p95 | p99 | Answers/s |
|---|---|---|---|---|---|---|
| 1 | 250 | 1,250 / 1,250 | 358 | 634 | 671 | 390 |
| 1 | 500 | 2,500 / 2,500 | 665 | 1,106 | 1,153 | 421 |
| 4 | 250 | 1,250 / 1,250 | 179 | 283 | 311 | 771 |
| 4 | 500 | 2,500 / 2,500 | 333 | 556 | 588 | 785 |

In a burst the server is the limit. Four workers record answers 1.9 times as fast as one
(785 against 421 per second at 500 players) and halve the p95 (556 ms against 1,106 ms).

Question fan-out to 500 players had a p95 of 30 to 43 ms in every run.

## What the load test found

The first burst runs failed: players waited for an `answer_received` that never came. The
backend log showed `redis.exceptions.MaxConnectionsError: Too many connections`. redis-py's
default connection pool holds 100 connections and raises as soon as all are in use; it does not
wait. More than 100 `submit_answer` handlers ran at once, so the extra handlers died before they
recorded the answer, with no reply to the player. In the two failed runs (250 and 500 players,
first question only) the log has 428 such dropped answers out of 750 sent. Players leaving all
at once failed the same way in the disconnect handler.

The fix is `redis_client.create_redis`: a `BlockingConnectionPool`, so a handler waits for a
free connection (`REDIS_MAX_CONNECTIONS`, `REDIS_POOL_WAIT_SECONDS`). After it, every burst run
above records every answer. `tests/unit/test_real_redis.py` keeps both sides: 300 concurrent
claims through a 5-connection blocking pool all succeed, and the same burst through the default
pool fails.

## Limits of these numbers

- One machine. The clients take CPU from the server, and there is no network delay.
- The earlier table covers one room. The classroom matrix holds total seats at 500.
- WebSocket transport only. With several workers, clients that fall back to HTTP long-polling
  need sticky sessions at the proxy; the tracked nginx config has none.
- The benchmarks predate the distributed timer change. See [recovery tests](realtime.md#question-deadline-recovery) for worker failures.
