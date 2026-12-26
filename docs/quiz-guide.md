# Running a quiz

Run commands from the [repository root](../README.md#run-locally) with the Python environment active. The Host and Admin links below use the Nginx build.

## Load the demo quiz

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

## Host interface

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

## Admin interface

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

## Player past quizzes

Signed-in players (NetID or local account — not guests) can open **Past quizzes** from the join
page to review every finished quiz they took: their answers, right/wrong, the correct answers,
points, and total. Games that were ended early are labelled *Abandoned*; questions they never
reached show only "Not played".

## Simulate players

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

## Authenticate the API examples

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

## Quiz import and export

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

## Export session scores

After a game session completes, any host of that course (or an admin) can download a CSV of all player scores:

```bash
curl -H "Authorization: Bearer $TOKEN" \
  "$BASE_URL/api/game/sessions/${SESSION_ID:?set SESSION_ID}/export" \
  -o scores.csv
```

Columns: `Player, Q1, Q2, …, Qn, Total`.

## Import a course roster

The Host app accepts a basic CSV or Canvas gradebook export and lets you map columns. See [basic roster](../sample_rosters/sample_roster.csv) and [gradebook](../sample_rosters/sample_roster_from_gradebook.csv). The file upload API below expects Canvas columns including `Student` and `SIS Login ID`.

```bash
curl -X POST "$BASE_URL/api/host/courses/${COURSE_ID:?set COURSE_ID}/roster" \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@sample_rosters/sample_roster_from_gradebook.csv"
```
