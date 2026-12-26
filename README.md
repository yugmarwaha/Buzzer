# Buzzer Game

A Jackbox-inspired real-time party quiz platform built for classroom use. A **Host** displays game state on a large screen while **Players** join and answer questions from their mobile browsers.

- Each quiz allows 1–500 players per room (default 150). The server limits concurrent live rooms to `MAX_ROOMS` (default 50).
- [Local benchmarks](docs/load-testing.md) cover a 500-player room and 1,000 simulated players across 20 rooms. The 50-room setting is a configurable limit.
- Multiple question types: multiple choice, true/false, fill in the blank, multi-select, pin drop (canvas), closest guess (number)
- Two grading modes: accuracy-based and participation-based (completeness)
- Local accounts and guest players (no account required)
- Live answer distribution, per-player scoring

## Prerequisites

| Tool | Minimum version | Purpose |
|---|---|---|
| Docker with Compose v2 | Compose with `up --wait` | Backend, MySQL, Redis and Nginx. Local benchmarks used OrbStack. |
| Node.js with npm | 20 | Develop or build the three frontend apps |
| Python | 3.12 | Local scripts and tests. Skip step 2 if using Docker for Python commands only. |

---

## First-time setup

### 1. Copy and configure environment

```bash
cp .env.template .env
```

Open `.env` and set:

| Variable | What to do |
|---|---|
| `MYSQL_ROOT_PASSWORD` | Choose a strong password |
| `MYSQL_PASSWORD` | Choose a strong password (used by the app) |
| `DATABASE_URL` | Update `change_me_app` to match `MYSQL_PASSWORD` |
| `ADMIN_USERNAME` | Username for the first admin account |
| `ADMIN_PASSWORD` | Password for the first admin account |
| `JWT_PRIVATE_KEY` | See step 3 |
| `JWT_PUBLIC_KEY` | See step 3 |

### 2. Create the Python virtual environment

Run the included setup script once after cloning. It creates `.venv`, installs all dependencies, and patches the activate script so your `.env` variables load automatically whenever the environment is activated:

```bash
bash scripts/setup_venv.sh
```

Then activate the environment (do this at the start of every terminal session):

```bash
source .venv/bin/activate        # macOS / Linux
```

Your shell prompt will show `(.venv)` when the environment is active, and variables like `ADMIN_USERNAME` and `ADMIN_PASSWORD` will already be set from your `.env`. All `python`, `pip`, `pytest`, and `alembic` commands below assume the environment is active.

> **Tip:** Most IDEs (VS Code, PyCharm) can detect `.venv` automatically and activate it for you in integrated terminals. In VS Code, open the Command Palette → *Python: Select Interpreter* and choose the `.venv` entry.

> **Windows:** The setup script targets bash (macOS/Linux). On Windows, create the venv manually (`python3.12 -m venv .venv`), install dependencies (`pip install -r backend/requirements.txt -r tests/integration/requirements.txt`), and load `.env` variables in your shell before running any scripts.

### 3. Generate JWT signing keys

The backend signs tokens with RS256. Run the included helper to generate a key pair and print the values ready to paste into `.env`:

```bash
# With the virtual environment active (cryptography is already installed):
python backend/scripts/generate_keys.py

# Or via Docker (no local Python required):
docker run --rm -i python:3.12-slim \
  sh -c "pip install cryptography -q && python" \
  < backend/scripts/generate_keys.py
```

Replace both `JWT_*` placeholders in `.env` with the generated values. Every worker needs the same pair. Keep `.env` private and reactivate the virtual environment after editing it.

### 4. Install frontend dependencies and optionally build

A root-level `package.json` manages a `concurrently` dev tool and provides convenience scripts:

```bash
npm install            # installs concurrently (root dev tool)
npm run install:all    # installs dependencies in all three frontend apps
npm run build          # for the Nginx URLs on port 8080
```

> **Note:** Running `npm run build` is only needed if you want the pre-built apps to be served by Nginx at `http://localhost:8080`. If you plan to use the Vite dev servers (the typical workflow), you can skip the build step entirely.

> **Note:** If the build fails with `EACCES: permission denied` on the `dist` directory, Docker likely created it as root before the build ran. Fix with: `sudo chown -R $(id -u):$(id -g) frontend/*/dist`

### 5. Start the Docker stack

> **Upgrading a database that already has quizzes (migration `004`)?** Every quiz now
> belongs to one course, and the migration never guesses which. Follow the reviewed-map
> procedure in [docs/design-host-admin.md §4](docs/design-host-admin.md#4-database-and-migration):
> run `docker compose run --rm backend python -m scripts.plan_game_courses`, review and complete
> `backend/migration_maps/game_course_map.json` (git-ignored; the planner also writes its
> report to `game_course_map.report.txt` there), finish or end every live room,
> **stop the backend**, back up, re-check, then `alembic upgrade head` and start the new backend.
> Fresh databases need none of this.

```bash
docker compose up -d
```

On first run, Docker builds the backend image and pulls MySQL, Redis, and Nginx. MySQL takes ~30 seconds to become healthy before the backend starts.

Use `--build` any time you change `requirements.txt` or the `Dockerfile`:

```bash
docker compose up -d --build
```

> **First run note:** On initial startup, MySQL takes 30–45 seconds to initialize the database user, and the backend will **wait — logging `admin_bootstrap_waiting_for_schema` every few seconds — until you run the migrations in the next step**, because its startup needs the database schema, which doesn't exist yet. Both behaviors are normal.

### 6. Run database migrations

Apply the Alembic schema migrations (this runs in its own one-off container, so it works while the backend is still waiting):

```bash
docker compose run --rm backend alembic upgrade head
```

This creates all tables. Within a few seconds the waiting backend picks up the new schema, finishes starting, and bootstraps the admin account from `ADMIN_USERNAME`/`ADMIN_PASSWORD` — no manual step needed.

---

## Accessing the application

The port 8080 URLs require `npm run build`. For live frontend development, use the [Vite servers](#starting-a-session).

| Interface | URL | Notes |
|---|---|---|
| Player app | http://localhost:8080/player/ | Mobile-optimised |
| Host app | http://localhost:8080/host/ | Large-screen display |
| Admin app | http://localhost:8080/admin/ | Users, courses, and course access (host work links to the Host app) |
| API (direct) | http://localhost:8000 | Bypasses Nginx |
| Interactive API docs | http://localhost:8000/api/docs | Swagger UI |
| Health check | http://localhost:8000/api/health | Dependencies, live rooms and occupied seats |
| Prometheus metrics | http://localhost:8000/api/metrics | Text exposition for local monitoring |

Log in to the Host or Admin app with the `ADMIN_USERNAME` / `ADMIN_PASSWORD` you set in `.env`.

---

## Development workflow

### Starting a session

Run these commands at the beginning of every development session.

**1. Activate the Python virtual environment** in any terminal where you will run Python tools (tests, migrations, scripts):

```bash
source .venv/bin/activate
```

If you ran `scripts/setup_venv.sh` during first-time setup, this also loads all your `.env` variables automatically (e.g. `ADMIN_PASSWORD`). This is not needed for the Docker stack itself — the backend runs inside its own container. It is needed whenever you run `pytest`, `alembic`, or any Python script directly in your terminal.

**2. Start the Docker stack** (backend, MySQL, Redis, Nginx):

```bash
docker compose up -d
```

The backend mounts `./backend` and runs with `--reload`, so any Python change takes effect immediately — no restart needed. Follow the logs with `docker compose logs -f backend`.

**3. Start all frontend dev servers** in a single terminal from the repo root:

```bash
npm run dev
```

This starts all three Vite dev servers concurrently with color-coded, labeled output. **Check the terminal output for the exact URLs** — Vite picks the next available port if the default is already in use, so the numbers may differ from the typical defaults shown below:

```
[host]   VITE ready  →  http://localhost:5173
[player] VITE ready  →  http://localhost:5174
[admin]  VITE ready  →  http://localhost:5175
```

Press `Ctrl+C` once to stop all three.

To start a single app instead:

```bash
npm run dev:host    # typically http://localhost:5173
npm run dev:player  # typically http://localhost:5174
npm run dev:admin   # typically http://localhost:5175
```

In each case, check the terminal output for the actual URL Vite is listening on.

The Vite dev servers watch your source files and hot-reload the browser instantly on every save — no manual rebuild step. All three proxy `/api` to the backend. Host and Player also proxy `/socket.io`. If their ports change, add the new origins to `CORS_ORIGINS` in `.env` and recreate the backend.

> **Backend only?** If you are only changing Python code, you can skip the frontend dev servers and use the pre-built apps at `http://localhost:8080/host/`, `http://localhost:8080/player/`, and `http://localhost:8080/admin/` instead.

### During a session

- **Backend changes** — saved automatically; uvicorn reloads the process within a second.
- **Frontend changes** — saved automatically; the browser hot-reloads via the Vite dev server.
- **Database model changes** — generate and apply a migration:

```bash
docker compose exec backend alembic revision --autogenerate -m "describe change"
docker compose exec backend alembic upgrade head
```

### Ending a session

When you are done, stop all running processes:

- Press `Ctrl+C` in each terminal running a Vite dev server.
- Stop the Docker stack:

```bash
docker compose down
```

If you made frontend changes during the session and want `localhost:8080` to reflect them (e.g. for integration testing), run a final build before stopping:

```bash
npm run build
```

### Other migration commands

```bash
# Apply all pending migrations
docker compose exec backend alembic upgrade head

# Revert the last migration
docker compose exec backend alembic downgrade -1
```

---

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

Use `--fast` to include timer-expiry cases with two-second questions. The test overlay enables development-only cleanup and shortens host-disconnect grace to three seconds. Host-disconnect tests skip when the grace period exceeds ten seconds.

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
request (`.github/workflows/ci.yml`). The GitHub workflow also starts the compose stack and runs
the integration tests.

### Load test

The driver creates test quizzes, signs guests in, synchronizes question starts and verifies acknowledgements, room isolation, scores and stored answers. Use the dedicated load-test project and the default local stress key. Keep the key out of real deployments.

```bash
WORKERS=1 LOAD_PORT=8020 docker compose -f docker-compose.loadtest.yml up -d --build --wait
python scripts/load_test.py --base-url http://127.0.0.1:8020 --stress-key local-load-test \
  --rooms 20 --players 50 --questions 5 --concurrency 0 --think-max 0 --seed 1 --json /tmp/buzzer-run.json
docker compose -f docker-compose.loadtest.yml down -v
```

This launches 1,000 players without a driver concurrency cap or simulated think time. Allow enough open files for the client sockets. For one large room use `--rooms 1 --players 500`. Use `WORKERS=4` on startup for the four-worker check.

[Results and methodology](docs/load-testing.md) include five runs per build on one worker and a separate four-worker check. Run `python scripts/compare_bursts.py` to validate the checked-in reports and recompute their medians. For worker crash, pause and reconnect tests, follow [Question deadline recovery](docs/realtime.md#question-deadline-recovery) on its dedicated stack.

### WebSocket smoke test

Run against a local test stack. The script creates a course, quiz and player, plays through a game and checks the socket events. Cleanup archives the quiz and attempts to delete the player. The course remains.

```bash
python scripts/smoke_test_websocket.py   # defaults to http://localhost:8000
```

Set `BASE_URL` to target another running local backend. Credentials come from the repository-root `.env` first, then `ADMIN_USERNAME` and `ADMIN_PASSWORD` in the shell.

### Simulate players

`scripts/simulate_players.py` populates a live room with realistic fake players so you can test the full game loop without real students. It creates temporary local accounts via the Admin API, connects them over WebSocket, and has them answer automatically. All dependencies are already installed by `scripts/setup_venv.sh`.

**Workflow**

1. Start the Docker stack and open the Host app.
2. Create a room and note the room code shown in the lobby.
3. In a separate terminal (with the virtual environment active), run:

```bash
python scripts/simulate_players.py --room ABCDE1
```

4. Press **Start** / **Next** on the host screen to advance through questions. Players answer automatically. Late players join after their randomised delay and print a message when they arrive.
5. By default the simulator attempts to delete temporary accounts and their scores. Use `--keep` to inspect session results afterward.

**Player profiles** and default mix:

| Profile | Default % | Behaviour |
|---------|-----------|-----------|
| `fast` | 25 % | Answers in 0.5–3 s; rarely skips |
| `normal` | 35 % | Answers in 3–8 s; occasionally skips |
| `slow` | 20 % | Answers in 8–18 s; more likely to skip |
| `absent` | 10 % | Never submits an answer |
| `late` | 10 % | Waits 25–70 s before joining, then answers at a normal pace |

**Common options**

```bash
# 40 players with a custom profile mix (remainder becomes "normal")
python scripts/simulate_players.py --room ABCDE1 --players 40 \
    --fast-pct 20 --slow-pct 20 --absent-pct 10 --late-pct 10

# Pass the exported game JSON so fast/normal players lean toward correct answers
python scripts/simulate_players.py --room ABCDE1 --players 30 \
    --game-json sample_games/classic_literature.json

# Custom fill-in-the-blank word pool (repeat a word to weight it higher)
python scripts/simulate_players.py --room ABCDE1 --players 25 \
    --fitb-words "spring,spring,summer,summer,summer,autumn,winter"

# Leave temporary accounts in the DB after the run (useful for inspecting scores)
python scripts/simulate_players.py --room ABCDE1 --keep
```

Admin credentials default to the `ADMIN_USERNAME` / `ADMIN_PASSWORD` environment variables loaded automatically by the virtual environment. Override them with `--admin-user` and `--admin-pass`, or point at a different backend with `--base-url http://localhost:8000`.

---

## Common operations

### Load the demo quiz

After running migrations, seed the database with a demo game that covers the basic question types (multiple choice, true/false, fill in the blank) and both grading modes:

```bash
python scripts/seed_demo.py
```

The script reuses **Demo Course** if present and skips creation if **Buzzer Demo** already exists. A fresh run creates that game with 9 questions (1 point each):

| # | Type | Grading | Question |
|---|------|---------|---------|
| 1 | Multiple choice | Accuracy | Which planet has the most moons? |
| 2 | True/False | Accuracy | A group of flamingos is called a 'flamboyance'. |
| 3 | Multiple choice | Completeness | What is your go-to comfort food? |
| 4 | Multiple choice | Accuracy | What is the largest land animal on Earth? |
| 5 | True/False | Accuracy | The Great Wall of China is visible from space. |
| 6 | True/False | Completeness | Do you prefer coffee over tea? |
| 7 | Fill in the blank | Accuracy (exact) | Chemical symbol for Gold? |
| 8 | Fill in the blank | Accuracy (fuzzy) | Who wrote 'Romeo and Juliet'? |
| 9 | Fill in the blank | Completeness | What country would you visit? |

### Host interface

The Host app (`http://localhost:8080/host/`) is course-first. Hosts see only the courses they
have **HOST** access to (admins see every course); HOST on a course gives access to every quiz,
the roster, and every session in it.

| Tab | What you can do |
|---|---|
| **Quizzes** | Create quizzes (they belong to that course permanently), import JSON, edit and reorder questions, export JSON, archive / restore, start a room. Quizzes can't be deleted — archive instead; archived quizzes keep their results but can't start rooms. |
| **Rooms** | See every open room in the course, including other hosts' rooms and stale ones ("Not running"). Only the host who started a room, or an admin, can end it. Ending a room with answers saves it as Abandoned. |
| **Roster** | Upload a Canvas gradebook or basic CSV; activate or deactivate entries. |
| **Sessions** | Finished sessions (completed, plus abandoned ones with answers) from any host of the course: download the scores CSV (Canvas or raw) and the HTML summary; merge guests (session starter or admin only). |

While a room using a quiz is open, that quiz and its questions are read-only. A question that
has been answered in any session can't be deleted. Downloads always show the questions as they
were asked, even after later edits.

### Admin interface

The Admin app (`http://localhost:8080/admin/`) is admin-first:

| Section | What you can do |
|---|---|
| **Users** | Create local accounts; grant or revoke course access (HOST/PLAYER). The user page shows, read-only, which quizzes that access implies — there are no per-quiz grants. |
| **Courses** | Create and edit courses; see each course's hosts and quiz counts; jump to it in the Host app. |
| **Guests** | View guest accounts; merge a guest's scores into a real netid account; delete stale guests. |

Quiz, roster, and session work happens in the Host app (the **Open Host app** link). Admins can
do everything a host can there. Behind nginx both apps share one origin, so you usually stay
signed in; on the separate Vite dev ports you sign in to each app separately (set
`VITE_HOST_APP_URL` in the admin app to point the link at the host dev server).

Log in with the `ADMIN_USERNAME` / `ADMIN_PASSWORD` from your `.env`.

### Player past quizzes

Signed-in players (NetID or local account — not guests) can open **Past quizzes** from the join
page to review every finished quiz they took: their answers, right/wrong, the correct answers,
points, and total. Games that were ended early are labelled *Abandoned*; questions they never
reached show only "Not played".

### Authenticate the API examples

In the activated virtual environment, set `BASE_URL` to the running backend and use the configured admin credentials. Set `GAME_ID`, `COURSE_ID` and `SESSION_ID` to the actual IDs for each example. The demo seed prints the course and game IDs.

```bash
export BASE_URL=http://localhost:8000
TOKEN=$(python - <<'PYTHON'
import os
import httpx

response = httpx.post(os.environ["BASE_URL"] + "/api/auth/login", json={
    "username": os.environ["ADMIN_USERNAME"],
    "password": os.environ["ADMIN_PASSWORD"],
})
response.raise_for_status()
print(response.json()["access_token"])
PYTHON
)
```

### Quiz import and export

Games (metadata + all questions including answer data) can be exported and re-imported as JSON files.

**Export** — in the Host app, open a quiz and click **Export JSON**. Or via the API:

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "$BASE_URL/api/host/games/${GAME_ID:?set GAME_ID}/export" \
  -o my_quiz.json
```

**Import** — in the Host app, click **Import JSON** on a course's Quizzes tab. This always creates a *new* quiz in that course — it never overwrites an existing one. Or via the API:

```bash
curl -X POST "$BASE_URL/api/host/courses/${COURSE_ID:?set COURSE_ID}/games/import" \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@my_quiz.json"
```

The older admin route still works for scripts, but now needs the course:
`curl -X POST "$BASE_URL/api/admin/games/import" -H "Authorization: Bearer $TOKEN" -F "file=@my_quiz.json" -F "course_id=${COURSE_ID:?set COURSE_ID}"`.
The file format has no course field, so unmodified version-1 files keep importing.

The file format is:

```json
{
  "format": "buzzer/game",
  "version": 1,
  "game": { "title": "...", "description": "...", "max_players": 150 },
  "questions": [
    {
      "type": "multiple_choice",
      "grading_type": "ACCURACY",
      "prompt": "...",
      "time_limit_seconds": 30,
      "points_value": 1000,
      "config": { "options": ["A", "B", "C", "D"] },
      "answer_data": { "answer_points": [1000, 0, 0, 0] }
    }
  ]
}
```

Question order is determined by array position; `order_index` is assigned automatically on import.

**Images (version 2).** A quiz whose questions use images exports as `"version": 2`. It adds an
`images` list, and each image field in a question's `config` holds that list's `key` instead of
a database id. Importing creates new image rows in the target course. A quiz without images
still exports as version 1, unchanged, and version-1 files keep importing. A version-1 file must
not contain image fields (a raw id from another server can't be trusted).

```json
{
  "format": "buzzer/game",
  "version": 2,
  "game": { "title": "...", "description": "...", "max_players": 150 },
  "questions": [
    {
      "type": "multiple_choice",
      "grading_type": "ACCURACY",
      "prompt": "Which graph is y = x²?",
      "time_limit_seconds": 30,
      "points_value": 1,
      "config": {
        "options": ["", "", "Neither"],
        "promptImageId": "img-1",
        "optionImageIds": ["img-2", "img-3", null]
      },
      "answer_data": { "answer_points": [1, 0, 0] }
    }
  ],
  "images": [
    { "key": "img-1", "filename": "axes.png", "content_type": "image/png", "data": "<base64>" }
  ]
}
```

Image fields: `promptImageId` (any type), `optionImageIds` (multiple choice and multi-select,
same length as `options`, `null` for an option without an image; an option needs text or an
image), `imageId` (Pin Drop background). Limits: PNG, JPEG, WebP or still GIF, at most 5 MiB
and 4096 px a side per image; at most 20 images and 20 MiB of image data per file; at most
30 MiB per file. Each entry's `data` is decoded and checked like an upload; its
`content_type` is ignored. Design: `docs/plans/t8-images.md`.

### Export session scores

After a game session completes, any host of that course (or an admin) can download a CSV of all player scores:

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "$BASE_URL/api/game/sessions/${SESSION_ID:?set SESSION_ID}/export" \
  -o scores.csv
```

Columns: `Player, Q1, Q2, …, Qn, Total`.

### Import a course roster

The Host app accepts a basic CSV or Canvas gradebook export and lets you map columns. See [basic roster](sample_rosters/sample_roster.csv) and [gradebook](sample_rosters/sample_roster_from_gradebook.csv). The file upload API below expects Canvas columns including `Student` and `SIS Login ID`.

```bash
curl -X POST "$BASE_URL/api/host/courses/${COURSE_ID:?set COURSE_ID}/roster" \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@sample_rosters/sample_roster_from_gradebook.csv"
```

### View structured logs

```bash
docker compose logs -f backend       # stream backend logs
```

### Reset the database (destructive)

```bash
docker compose down -v               # removes the MySQL volume
docker compose up -d --build
docker compose run --rm backend alembic upgrade head   # the waiting backend finishes startup on its own
```

---

## Project structure

```
buzzer/
├── backend/
│   ├── app/
│   │   ├── routers/        HTTP endpoints (auth, game, host, player, admin, images, health)
│   │   ├── services/       Scoring, Redis state, timers, metrics and other services
│   │   ├── websocket/      Socket.io gateway and JWT middleware
│   │   ├── models/         SQLAlchemy ORM models
│   │   ├── schemas/        Pydantic request/response schemas
│   │   └── migrations/     Alembic schema migrations
│   ├── scripts/
│   │   └── generate_keys.py   RS256 key-pair generator
│   └── requirements.txt
├── frontend/
│   ├── host/               React app — host/display screen  (typically port 5173 in dev)
│   ├── player/             React app — player mobile browser (typically port 5174 in dev)
│   └── admin/              React app — admin management UI   (typically port 5175 in dev)
├── nginx/
│   └── nginx.dev.conf      Reverse-proxy config
├── mysql-init/             Notes only. Compose does not mount this directory.
├── monitoring/             Prometheus and Grafana configuration
├── docs/benchmarks/        Raw load-test results
├── scripts/
│   ├── load_test.py              Multi-room load driver
│   ├── compare_bursts.py         Audit 1,000-player runs
│   ├── check_monitoring.py       Metrics and dashboard checks
│   ├── check_timer_recovery.py   Worker failure checks
│   ├── smoke_test_websocket.py   End-to-end WebSocket smoke test
│   ├── simulate_players.py       Multi-profile async player simulator
│   └── seed_demo.py              Seeds a demo course and game
├── tests/
│   ├── unit/               Unit and Redis concurrency tests
│   └── integration/        Pytest integration test suite
├── sample_games/           Example game JSON files for import
├── sample_rosters/         Example Canvas gradebook CSV files for roster import
├── docker-compose.yml
├── docker-compose.loadtest.yml
├── docker-compose.monitoring.yml
├── .env.template           Copy to .env and fill in before first run
└── .claude/                Claude Code settings, rules, and skills
```

---

## Architecture overview

```
Browser (HTTP)
      │
      ▼
   Nginx :8080
   ├── /api/*      → FastAPI backend :8000
   ├── /socket.io/ → FastAPI backend :8000  (WebSocket upgrade)
   ├── /host/      → Host React app   (static)
   ├── /player/    → Player React app (static)
   └── /admin/     → Admin React app  (static)
                          │
                     FastAPI :8000
                     ├── SQLAlchemy → MySQL :3306
                     └── redis-py   → Redis :6379
```

Real-time communication uses **Socket.io** (python-socketio on the server, socket.io-client in the browser). Game state is stored in Redis for low-latency reads; the server commits answers to MySQL in short batches before acknowledging them.

### Local monitoring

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

See [load-test results](docs/load-testing.md) for the latest 1,000-player comparison and the earlier classroom matrix. [Realtime behavior](docs/realtime.md) covers scoring, shared deadlines and crash recovery.
