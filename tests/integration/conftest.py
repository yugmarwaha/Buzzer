"""
Session-level fixtures for the Buzzer integration test suite.

Stack lifecycle
---------------
The `docker_stack` fixture detects whether the stack is already running
(by calling /api/health).  If it is, nothing is started or stopped — the
dev stack is used as-is.  If it is not, `docker compose up -d --build` is
run from the repo root and `docker compose down` is called on teardown.

--fast flag
-----------
Timer-expiry scenarios always use two-second questions. Pass --fast to
shorten the other game-flow questions as well.

Test isolation
--------------
Every test gets a freshly-created game (course + game + questions) and a new
room, so tests are independent and can run in any order.  Quizzes can't be
deleted through the API (their results are kept), so teardown runs the
test-only `scripts.cleanup_test_quiz` inside the backend container.  It removes
the quiz, its sessions/scores/snapshots and its Redis keys, and refuses any quiz
outside a `Test Course <8 hex>` course.  Courses and users have no delete path in
the API, so `docker_stack` runs `scripts.cleanup_test_quiz --sweep` at the start and end
of the session: it removes every course and user the suite created, leaving real data.

Set BUZZER_TEST_COMPOSE to target a different compose project, e.g.
    BUZZER_TEST_COMPOSE="docker compose -p buzzer_t4test -f /path/compose.yml"
"""
from __future__ import annotations

import asyncio
import os
import secrets
import shlex
import subprocess
import time
import logging
import pathlib
from typing import Generator

import httpx
import pytest

logger = logging.getLogger(__name__)


# Reuse TCP connections between test requests, but never carry a login's
# refresh cookie to another actor. Tests pass credentials per request.
def _clear_cookies(response):
    http.cookies.clear()


http = httpx.Client(event_hooks={"response": [_clear_cookies]})


def pytest_sessionfinish(session, exitstatus):
    http.close()

# ---------------------------------------------------------------------------
# Repository root (two levels up from this file)
# ---------------------------------------------------------------------------
_REPO_ROOT = pathlib.Path(__file__).parent.parent.parent


# ---------------------------------------------------------------------------
# pytest options
# ---------------------------------------------------------------------------

def pytest_addoption(parser):
    parser.addoption("--shard", help="Run one 1-based slice of the suite, e.g. 2/10")
    parser.addoption(
        "--base-url",
        default="http://localhost:8000",
        help="Backend base URL (default: http://localhost:8000)",
    )
    parser.addoption(
        "--fast",
        action="store_true",
        default=False,
        help="Use two-second timers for all game-flow questions",
    )


# ---------------------------------------------------------------------------
# Simple config fixtures
# ---------------------------------------------------------------------------

def pytest_collection_modifyitems(config, items):
    shard = config.getoption("--shard")
    if shard is None:
        return
    try:
        index, count = map(int, shard.split("/"))
    except ValueError:
        raise pytest.UsageError("Expected --shard INDEX/COUNT") from None
    if not 1 <= index <= count:
        raise pytest.UsageError("Expected 1 <= INDEX <= COUNT")

    # Distribute tests that deliberately wait for timers/absent events.
    # Estimates affect placement only. Keep fixture order within each shard.
    waits = {
        "test_closing_one_of_two_host_sockets_is_not_a_disconnect": 4,
        "test_rejoin_room_keeps_the_claimed_role": 3,
        "test_start_after_end_writes_nothing": 2,
        "test_end_in_progress_room_keeps_answers": 2,
        "test_cleanup_removes_quiz_and_redis_but_keeps_course_and_users": 2,
        "test_end_racing_fresh_answer_and_advance": 1.5,
        "test_host_disconnect_timer_ends_room": 1,
        "test_rooms_tab_answered_count": 1,
        "test_start_game_racing_end_of_lobby_room": 1,
    }

    def weight(item):
        if "timer_expiry" in item.name:
            return 2.5
        return waits.get(item.originalname, 0) + 0.25

    loads = [0.0] * count
    assignment = {}
    for item in sorted(items, key=weight, reverse=True):
        slot = min(range(count), key=loads.__getitem__)
        assignment[item] = slot
        loads[slot] += weight(item)
    selected = [item for item in items if assignment[item] == index - 1]
    deselected = [item for item in items if assignment[item] != index - 1]
    config.hook.pytest_deselected(items=deselected)
    items[:] = selected


@pytest.fixture(scope="session")
def base_url(request) -> str:
    return request.config.getoption("--base-url").rstrip("/")


@pytest.fixture(scope="session")
def fast_mode(request) -> bool:
    return request.config.getoption("--fast")


# ---------------------------------------------------------------------------
# Docker stack lifecycle
# ---------------------------------------------------------------------------

def _is_healthy(url: str) -> bool:
    try:
        r = http.get(f"{url}/api/health", timeout=3.0)
        return r.status_code == 200
    except Exception:
        return False


def _wait_healthy(url: str, timeout: int = 120) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _is_healthy(url):
            return
        time.sleep(2)
    raise RuntimeError(
        f"Stack at {url} did not become healthy within {timeout}s. "
        "Check `docker compose logs backend`."
    )


def _can_clean_up(base_url: str) -> bool:
    """Cleanup runs inside the backend container, so it can only reach a local stack or the
    compose project named by BUZZER_TEST_COMPOSE."""
    host = httpx.URL(base_url).host
    return host in ("localhost", "127.0.0.1") or bool(os.environ.get("BUZZER_TEST_COMPOSE"))


@pytest.fixture(scope="session")
def docker_stack(base_url: str):
    """
    Ensure the Docker stack is running for the test session.
    If it was already running before the session, it is left running afterwards.

    On a stack cleanup can reach, sweeps all suite-created courses and users at the start
    (leftovers of a crashed run) and at the end, so only real data stays
    (`scripts.cleanup_test_quiz --sweep`).
    """
    if hosted_stack():
        # Collect tests and import cleanup helpers while the server starts.
        # Never fall back to a different Compose stack on CI.
        from scripts.cleanup_test_quiz import cleanup  # noqa: F401

        deadline = time.monotonic() + 30
        while not _is_healthy(base_url):
            if time.monotonic() >= deadline:
                pytest.fail(f"Hosted backend did not start at {base_url}")
            time.sleep(0.1)
        already_running = True
    else:
        already_running = _is_healthy(base_url)

    if not already_running:
        logger.info("Stack not detected — running docker compose up --build")
        subprocess.run(
            ["docker", "compose", "up", "-d", "--build"],
            check=True,
            cwd=_REPO_ROOT,
        )
        logger.info("Waiting for stack to become healthy…")
        _wait_healthy(base_url)
        logger.info("Stack is healthy")

    sweep = _can_clean_up(base_url)
    if sweep:
        sweep_test_data()

    yield

    if sweep:
        sweep_test_data()

    if not already_running:
        logger.info("Tearing down stack started by this session")
        subprocess.run(
            ["docker", "compose", "down"],
            check=True,
            cwd=_REPO_ROOT,
        )


# ---------------------------------------------------------------------------
# Admin token (session-scoped — one login for the whole session)
# ---------------------------------------------------------------------------

@pytest.fixture(scope="session")
def admin_token(docker_stack, base_url: str) -> str:
    """
    Log in as the admin user and return an access token.
    Credentials are read from the .env file (ADMIN_USERNAME / ADMIN_PASSWORD).
    """
    env_path = _REPO_ROOT / ".env"
    env_vars: dict[str, str] = {}
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, _, v = line.partition("=")
                env_vars[k.strip()] = v.strip()

    username = env_vars.get("ADMIN_USERNAME") or os.environ.get("ADMIN_USERNAME", "admin")
    password = env_vars.get("ADMIN_PASSWORD") or os.environ.get("ADMIN_PASSWORD", "changeme123")

    r = http.post(
        f"{base_url}/api/auth/login",
        json={"username": username, "password": password},
        timeout=10.0,
    )
    assert r.status_code == 200, (
        f"Admin login failed ({r.status_code}): {r.text}\n"
        f"Set ADMIN_USERNAME / ADMIN_PASSWORD in .env or environment."
    )
    token = r.json().get("access_token")
    assert token, "Login response missing access_token"
    logger.info("Admin login OK")
    return token


# ---------------------------------------------------------------------------
# Per-test game setup / teardown
# ---------------------------------------------------------------------------

def _admin_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture(scope="session")
def cleanup_reachable(base_url: str) -> None:
    """Skip unless teardown's cleanup can reach the stack (a local one, or the compose
    project named by BUZZER_TEST_COMPOSE). Session-scoped and listed first by `game_setup`
    so the skip happens before `docker_stack` or `admin_token` touch anything."""
    host = httpx.URL(base_url).host
    if not _can_clean_up(base_url):
        pytest.skip(
            f"game_setup needs to clean up after itself; {host} is not a local stack "
            "(set BUZZER_TEST_COMPOSE to target another compose project)"
        )


@pytest.fixture()
def game_setup(
    cleanup_reachable, docker_stack, base_url: str, admin_token: str, fast_mode: bool
):
    """
    Creates a Course, Game, and Questions for one test scenario.

    Yields a dict:
        {
            "course_id": int,
            "game_id":   int,
            "question_ids": list[int],   # in question order
        }

    Teardown runs the test-only cleanup_test_quiz script (removes the quiz and everything
    it created in MySQL and Redis). Skipped unless the stack is local, since cleanup
    can only reach a local/compose backend (see `cleanup_reachable`).
    """
    import uuid as _uuid
    tag = _uuid.uuid4().hex[:8]

    headers = _admin_headers(admin_token)

    # --- Course ---
    r = http.post(
        f"{base_url}/api/admin/courses",
        json={"name": f"Test Course {tag}", "semester": "Test"},
        headers=headers,
        timeout=10.0,
    )
    assert r.status_code == 201, f"Create course failed: {r.text}"
    course_id: int = r.json()["id"]

    # --- Game (belongs to the course from creation) ---
    r = http.post(
        f"{base_url}/api/admin/games",
        json={
            "course_id": course_id,
            "title": f"Test Game {tag}",
            "description": "Integration test game",
        },
        headers=headers,
        timeout=10.0,
    )
    assert r.status_code == 201, f"Create game failed: {r.text}"
    game_id: int = r.json()["id"]

    yield {
        "course_id": course_id,
        "game_id": game_id,
        "fast_mode": fast_mode,
    }

    # --- Teardown: test-only script (the API has no whole-quiz delete) ---
    cleanup_test_quiz(game_id)
    # Courses have no DELETE endpoint; the session-end sweep in `docker_stack` removes them.


def hosted_stack() -> bool:
    return (
        os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
        and os.getenv("BUZZER_TEST_COMPOSE") == "bash scripts/ci_exec.sh"
    )


def _compose_cmd() -> list[str]:
    return shlex.split(os.environ.get("BUZZER_TEST_COMPOSE", "docker compose"))


def cleanup_test_quiz(*game_ids: int) -> None:
    """Use one backend process per teardown, checking each quiz's course."""
    if not game_ids:
        return
    if hosted_stack():
        _hosted_cleanup(game_ids=list(game_ids))
        return
    args = [arg for gid in game_ids for arg in ("--game-id", str(gid))]
    result = run_backend_script("scripts.cleanup_test_quiz", *args)
    assert result.returncode == 0, (
        f"cleanup_test_quiz failed ({result.returncode}): {result.stdout}{result.stderr}"
    )


def _hosted_cleanup(*, game_ids=None, image_ids=None, sweep=False):
    # Same cleanup and safety checks as the CLI, without re-importing the
    # backend per fixture. Async tests already have a running loop.
    from concurrent.futures import ThreadPoolExecutor
    from scripts.cleanup_test_quiz import cleanup

    with ThreadPoolExecutor(max_workers=1) as pool:
        task = cleanup(game_ids or [], image_ids or [], sweep)
        code = pool.submit(asyncio.run, task).result()
        assert code == 0, f"cleanup failed ({code})"


def cleanup_test_images(image_ids):
    if hosted_stack():
        _hosted_cleanup(image_ids=[int(i) for i in image_ids])
        return
    args = [a for i in image_ids for a in ("--image-id", i)]
    result = run_backend_script("scripts.cleanup_test_quiz", *args)
    assert result.returncode == 0, result.stdout + result.stderr


def sweep_test_data() -> None:
    """Remove every course and user the suite creates, in MySQL and Redis."""
    if hosted_stack():
        _hosted_cleanup(sweep=True)
        return
    result = run_backend_script("scripts.cleanup_test_quiz", "--sweep")
    assert result.returncode == 0, (
        f"cleanup_test_quiz --sweep failed ({result.returncode}): "
        f"{result.stdout}{result.stderr}"
    )
    logger.info(result.stdout.strip().splitlines()[-1] if result.stdout.strip() else "swept")


def run_backend_script(*args: str) -> subprocess.CompletedProcess:
    """Run `python -m <args>` inside the backend container (used by the T4 tests)."""
    return subprocess.run(
        _compose_cmd() + ["exec", "-T", "backend", "python", "-m", *args],
        cwd=_REPO_ROOT,
        capture_output=True,
        text=True,
    )


# ---------------------------------------------------------------------------
# Shared T4 test users (fixed usernames, got-or-created, removed by the session sweep)
# ---------------------------------------------------------------------------

T4_USERNAMES = ("t4_host_a", "t4_host_b", "t4_host_c", "t4_player", "t4_player2")


@pytest.fixture(scope="session")
def t4_users(base_url: str, admin_token: str) -> dict[str, dict]:
    """
    Returns {username: {"id", "token"}} for the shared T4 users.

    Each run resets their passwords to a random value, so no known password
    persists. Refuses to run against anything but a local stack.
    """
    host = httpx.URL(base_url).host
    if host not in ("localhost", "127.0.0.1"):
        pytest.skip(f"Shared test users are only created on a local stack, not {host}")

    headers = _admin_headers(admin_token)
    existing = {
        u["username"]: u
        for u in http.get(f"{base_url}/api/admin/users", headers=headers, timeout=10.0).json()
    }
    users: dict[str, dict] = {}
    for name in T4_USERNAMES:
        password = secrets.token_urlsafe(18)
        if name in existing:
            uid = existing[name]["id"]
            r = http.put(
                f"{base_url}/api/admin/users/{uid}",
                json={"password": password},
                headers=headers,
                timeout=10.0,
            )
            assert r.status_code == 200, f"Reset {name} failed: {r.text}"
        else:
            r = http.post(
                f"{base_url}/api/admin/users",
                json={"username": name, "display_name": name, "password": password},
                headers=headers,
                timeout=10.0,
            )
            assert r.status_code == 201, f"Create {name} failed: {r.text}"
            uid = r.json()["id"]
        r = http.post(
            f"{base_url}/api/auth/login",
            json={"username": name, "password": password},
            timeout=10.0,
        )
        assert r.status_code == 200, f"Login {name} failed: {r.text}"
        users[name] = {"id": uid, "token": r.json()["access_token"]}
    return users


def create_questions(
    base_url: str,
    admin_token: str,
    game_id: int,
    scenario,
    fast_mode: bool,
) -> list[int]:
    """
    POST each QuestionSpec to the admin API and return the assigned question IDs.
    When fast_mode is True, time_limit_seconds is overridden to 2.
    """
    headers = _admin_headers(admin_token)
    ids = []
    for q in scenario.questions:
        body = {
            "type": q.type,
            "grading_type": q.grading_type,
            "prompt": q.prompt,
            "config": q.config,
            "answer_data": q.answer_data,
            "points_value": q.points_value,
            "time_limit_seconds": 2 if fast_mode else q.time_limit_seconds,
        }
        r = http.post(
            f"{base_url}/api/admin/games/{game_id}/questions",
            json=body,
            headers=headers,
            timeout=10.0,
        )
        assert r.status_code == 201, f"Create question failed: {r.text}"
        ids.append(r.json()["id"])
    return ids


def create_room(base_url: str, admin_token: str, course_id: int, game_id: int) -> str:
    """Create a game room and return the 6-char room code. (course_id is optional for
    the API — it always comes from the quiz — but must match when sent.)"""
    r = http.post(
        f"{base_url}/api/game/rooms",
        json={"course_id": course_id, "game_id": game_id},
        headers=_admin_headers(admin_token),
        timeout=10.0,
    )
    assert r.status_code == 201, f"Create room failed: {r.text}"
    return r.json()["room_code"]


def create_guest_tokens(
    base_url: str, room_code: str, n: int
) -> list[str]:
    """Register n guest players for a room and return their access tokens."""
    import uuid as _uuid
    tokens = []
    for i in range(n):
        uid = _uuid.uuid4().hex[:6]
        r = http.post(
            f"{base_url}/api/auth/guest",
            json={
                "display_name": f"TestPlayer{i}_{uid}",
                "email": f"testplayer{i}.{uid}@example.com",
                "room_code": room_code,
            },
            timeout=10.0,
        )
        assert r.status_code == 200, f"Guest token {i} failed: {r.text}"
        tokens.append(r.json()["access_token"])
    return tokens
