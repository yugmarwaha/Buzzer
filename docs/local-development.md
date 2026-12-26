# Local development

Start with the [setup instructions](../README.md#run-locally). Run the commands below from the repository root. For Python tools, activate the environment with `source .venv/bin/activate`.

## Development commands

| Task | Command |
| --- | --- |
| Start the backend and dependencies | `docker compose up -d backend` |
| Follow logs | `docker compose logs -f backend` |
| Start a single frontend | `npm run dev:host`, `npm run dev:player` or `npm run dev:admin` |
| Rebuild all static frontends | `npm run build` |
| Check themes and hardcoded colors | `npm run check:theme && npm run check:colors` |
| Generate a migration for review | `docker compose exec backend alembic revision --autogenerate -m "describe change"` |
| Apply migrations | `docker compose exec backend alembic upgrade head` |
| Stop the stack and keep MySQL data | `docker compose down` |

The development backend reloads Python files. Rebuild the container after dependency changes. Vite proxies `/api` for all apps and `/socket.io` for Host and Player. If the ports change, update `CORS_ORIGINS` and recreate the backend.

For an existing database that predates course ownership, read the [migration 004 procedure](design-host-admin.md#4-database-and-migration) before starting the new backend. For an existing local `.env` using the bundled MySQL container, append `?unix_socket=/var/run/mysqld/mysqld.sock` to the default database URL if missing. External database connections need their own connection settings.

On Windows, run the setup script through WSL or create a Python 3.12 environment and install `backend/requirements.txt` and `tests/integration/requirements.txt`. Load the environment variables in the shell before running the scripts.

## Join from a phone

Connect both devices to the same trusted network. Add the computer’s LAN origin (for example, `http://192.168.1.42:8080`) to the comma-separated `CORS_ORIGINS` in `.env`. Run `docker compose up -d --force-recreate backend nginx`. Open the Host app at that origin with `/host/` so the QR code points to an address the phone can reach. The player can also open `/player/` at that origin and enter the code.

## Testing

### Integration test suite

Use a dedicated Compose project. Fixtures create users, courses and quizzes, and sweep test data at startup and teardown. The migration tests also create scratch databases. Run the following from the repository root in a terminal with the virtual environment active and port 8032 free.

```bash
export LOAD_PORT=8032 WORKERS=1
override=$(mktemp /tmp/buzzer-integration.XXXXXX)
cat > "$override" <<'YAML'
services:
  backend:
    environment:
      APP_ENV: development
      HOST_GRACE_SECONDS: 3
YAML
export BUZZER_TEST_COMPOSE="docker compose -p buzzer_integration -f docker-compose.loadtest.yml -f $override"
docker compose -p buzzer_integration -f docker-compose.loadtest.yml -f "$override" up -d --build --wait
export BASE_URL=http://127.0.0.1:8032
curl -fsS "$BASE_URL/api/health"
```

Confirm the response says `healthy` before running pytest. If the target is unreachable, the fixture attempts to start the default development stack. Keep the same shell so cleanup uses the correct Compose project.

```bash
python -m pytest tests/integration/ --base-url "$BASE_URL" -q
```

Timer-expiry cases run by default with two-second questions. Use `--fast` to shorten the remaining game-flow timers too. The test overlay enables development-only cleanup and shortens host-disconnect grace to three seconds. Host-disconnect tests skip when the grace period exceeds ten seconds.

When done, remove the isolated test containers and volumes, then close the test shell.

```bash
docker compose -p buzzer_integration -f docker-compose.loadtest.yml -f "$override" down -v
unset BUZZER_TEST_COMPOSE BASE_URL LOAD_PORT WORKERS override
```

### Unit tests

No stack needed. They cover scoring, auth, and the race-condition fixes with a fake Redis:

```bash
(cd tests/unit && PYTHONPATH=../../backend python -m pytest -q)
```

`test_real_redis.py` repeats the concurrency tests against a real Redis server (locks, the
player limit, exactly-once claims, host presence, deadline recovery, score rollback and the connection pool under a burst). It is
skipped unless `REDIS_TEST_URL` is set. The database it names is **flushed** before every test,
so use a throwaway server:

```bash
docker run --rm -d --name buzzer-test-redis -p 127.0.0.1:6390:6379 redis:7.0-alpine
(cd tests/unit && REDIS_TEST_URL=redis://127.0.0.1:6390/15 \
  PYTHONPATH=../../backend python -m pytest -q)
docker stop buzzer-test-redis
```

CI runs the unit tests with a real Redis on every merge request (`.gitlab-ci.yml`) and pull
request (`.github/workflows/ci.yml`). GitHub Actions runs lint, three frontend type checks,
unit tests and all integration tests in parallel. Each disposable Ubuntu runner
starts its own MySQL service, Redis container and backend. Migration tests create
independent scratch databases while the backend starts. Each migration command runs
in a fresh child process with third-party libraries preloaded. The hosted runner scripts
are CI-only. Use the isolated Compose instructions above for local development.

Each integration job splits the migration and live suites separately. To reproduce
the second of ten jobs on the local test stack, run both commands from the repo root.
Use the full suite command above to run all cases without sharding.

```bash
python -m pytest tests/integration/test_t4_migration.py --base-url "$BASE_URL" --shard 2/10
python -m pytest tests/integration/ --ignore=tests/integration/test_t4_migration.py --base-url "$BASE_URL" --shard 2/10
```

The scheduler spreads tests with real timers across runners. Race repetitions
appear individually in pytest output. Assignments can change as tests are added.

### Load test

The driver creates test quizzes, signs guests in, synchronizes question starts and verifies acknowledgements, room isolation, scores and stored answers. Use the dedicated load-test project and the default local stress key. Keep the key out of real deployments.

```bash
WORKERS=1 LOAD_PORT=8020 docker compose -f docker-compose.loadtest.yml up -d --build --wait
python scripts/load_test.py --base-url http://127.0.0.1:8020 --stress-key local-load-test \
  --rooms 20 --players 50 --questions 5 --concurrency 0 --think-max 0 --seed 1 --json /tmp/buzzer-run.json
docker compose -f docker-compose.loadtest.yml down -v
```

This launches 1,000 players without a driver concurrency cap or simulated think time. Allow enough open files for the client sockets. For one large room use `--rooms 1 --players 500`. Use `WORKERS=4` on startup for the four-worker check.

[Results and methodology](load-testing.md) include five runs per build on one worker and a separate four-worker check. Run `python scripts/compare_bursts.py` to validate the checked-in reports and recompute their medians. For worker crash, pause and reconnect tests, follow [Question deadline recovery](realtime.md#question-deadline-recovery) on its dedicated stack.

### WebSocket smoke test

Run against a local test stack. The script creates a course, quiz and player, plays through a game and checks the socket events. Cleanup archives the quiz and attempts to delete the player. The course remains.

```bash
python scripts/smoke_test_websocket.py   # defaults to http://localhost:8000
```

Set `BASE_URL` to target another running local backend. Credentials come from the repository-root `.env` first, then `ADMIN_USERNAME` and `ADMIN_PASSWORD` in the shell.

## Local monitoring

For a clean OrbStack check, use the isolated load-test stack with two room slots. Ports 8030, 3003 and 9090 must be free. Run from the repository root:

```sh
LOAD_MAX_ROOMS=2 LOAD_PORT=8030 docker compose -p buzzer_e2e -f docker-compose.loadtest.yml -f docker-compose.monitoring.yml up -d --build --wait
python scripts/check_monitoring.py
```

Use the load driver's Python dependencies and the default local stress key. The
check creates test quizzes and plays a game, races two creates for one slot,
rejoins a player and queries all six panels through Grafana. See
[Grafana](http://127.0.0.1:3003/d/buzzer) and [Prometheus](http://127.0.0.1:9090).
Anonymous dashboard access is for local testing only. Keep the ports private.
After viewing the dashboard, stop the test stack with `docker compose -p buzzer_e2e -f docker-compose.loadtest.yml -f docker-compose.monitoring.yml down`.

`/api/health?details=false` checks only dependencies. The default response keeps
`activeRooms` (lobby and in-progress) and `activePlayers` (occupied seats, even
while disconnected). Admission and collection use the same Redis index. Room
reservations expire after 30 seconds. Startup discovers pre-existing rooms.
`/api/metrics` includes authenticated sockets across workers, HTTP 4xx/5xx and
socket error events, and accepted answer processing time through acknowledgement.
The histogram count gives throughput. Worker deltas flush every second, so a
crash can lose the last batch. Socket gauges expire after six seconds.

See [load-test results](load-testing.md) for the latest 1,000-player comparison and the earlier classroom matrix. [Realtime behavior](realtime.md) covers scoring, shared deadlines and crash recovery.
