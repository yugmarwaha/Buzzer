# Buzzer

A real-time classroom quiz app. The instructor projects a question, students answer on their phones, and the class sees the results. Students can join as guests with a room code or QR code.

<table>
<tr><th width="77%">Instructor screen</th><th width="23%">Student phone</th></tr>
<tr>
<td><img src="docs/screenshots/question.png" alt="Host showing a data structures question with four of six answers received"></td>
<td><img src="docs/screenshots/player.png" alt="Student choosing among four answers on a phone"></td>
</tr>
<tr>
<td><img src="docs/screenshots/results.png" alt="Class results with four correct answers and a 100 percent response rate"></td>
<td><img src="docs/screenshots/feedback.png" alt="Student feedback showing a correct answer and 100 points"></td>
</tr>
</table>

<details>
<summary>Quiz library and course administration</summary>

![Host quiz library for a Data Structures course](docs/screenshots/quizzes.png)

![Admin course list with enrollment and quiz counts](docs/screenshots/admin.png)

</details>

## Run locally

You need Docker with Compose v2 (OrbStack works), Node.js 20 with npm, and Python 3.12+. Run these commands from the repository root.

**1. Configure the app.** On a fresh clone, create `.env` and generate a signing key pair.

```bash
cp .env.template .env
bash scripts/setup_venv.sh
.venv/bin/python backend/scripts/generate_keys.py
```

Replace both JWT placeholders in `.env` with the generated values. Set `MYSQL_ROOT_PASSWORD`, `MYSQL_PASSWORD`, `ADMIN_USERNAME` and `ADMIN_PASSWORD`. Match the password in `DATABASE_URL` to `MYSQL_PASSWORD` and keep the socket option for local MySQL. Keep `.env` private.

**2. Start the stack.** For an existing database with quizzes from before migration 004, follow the [upgrade guide](docs/design-host-admin.md#4-database-and-migration) first.

```bash
source .venv/bin/activate
npm install
npm run install:all
npm run build
docker compose up -d --build
docker compose run --rm backend alembic upgrade head
```

The backend waits for the schema on first startup, then creates the admin account. Once [health](http://localhost:8000/api/health) reports `healthy`, run `python scripts/seed_demo.py` to add a nine-question demo.

**3. Play a round.** Sign in to [Host](http://localhost:8080/host/) with the admin credentials, open **Demo Course**, and start a room for **Buzzer Demo**. Open [Player](http://localhost:8080/player/) in a private window to join as a guest. For [phone access over Wi-Fi](docs/local-development.md#join-from-a-phone), use the computer’s LAN address.

[Admin](http://localhost:8080/admin/) manages courses, accounts and access. Run `docker compose down` to stop the stack.

## Development

FastAPI and Socket.IO serve three React apps. Redis tracks rooms, scores and question deadlines. MySQL stores quizzes and answers. Players receive confirmation after the database commit.

| Task | Command |
| --- | --- |
| Start the Vite apps | `npm run dev` (Host 5173, Player 5174, Admin 5175) |
| Run unit tests | `(cd tests/unit && PYTHONPATH=../../backend python -m pytest -q)` |
| Check a full game on a test stack | `python scripts/smoke_test_websocket.py` |
| Verify recorded benchmarks | `python scripts/compare_bursts.py` |

- [Local development](docs/local-development.md) covers isolated integration tests, Redis tests, Prometheus and Grafana.
- [Quiz guide](docs/quiz-guide.md) covers grading, simulation, roster import and score exports.
- [Realtime behavior](docs/realtime.md) explains scoring, reconnects and timer recovery.
- [Load tests](docs/load-testing.md) cover up to 500 players in one room and 1,000 simulated players across 20 rooms.
