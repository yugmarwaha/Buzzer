#!/usr/bin/env bash
# Only the ephemeral Ubuntu runner has the expected empty MySQL service.
set -euo pipefail
[[ ${RUNNER_ENVIRONMENT:-} == github-hosted && ! -e .env ]]
export MYSQL_ROOT_PASSWORD=root
export DATABASE_URL='mysql+asyncmy://app_user:ci_only@localhost/buzzer?unix_socket=/var/run/mysqld/mysqld.sock'
export REDIS_URL=redis://127.0.0.1:6379/0
export ADMIN_USERNAME=admin ADMIN_PASSWORD=change_me_admin HOST_GRACE_SECONDS=1
export BUZZER_TEST_COMPOSE='bash scripts/ci_exec.sh'
export PYTHONPATH="$PWD/backend"
export PYTHONHASHSEED=0

(
    sudo systemctl start mysql
    mysql -uroot -p"$MYSQL_ROOT_PASSWORD" <<'SQL'
CREATE DATABASE buzzer;
CREATE USER 'app_user'@'%' IDENTIFIED BY 'ci_only';
GRANT ALL PRIVILEGES ON buzzer.* TO 'app_user'@'%';
SQL
) &
mysql_pid=$!
wait_for_setup() {
    local status="$RUNNER_TEMP/$1.status"
    if ! timeout 45 bash -c 'until test -s "$1"; do sleep 0.1; done' _ "$status" ||
        [[ $(cat "$status") != 0 ]]; then
        cat "$RUNNER_TEMP/bootstrap.log" >&2
        exit 1
    fi
}
wait_for_setup uv
# Ubuntu 24.04 ships Python 3.12. Keep packages out of the system interpreter.
uv="$RUNNER_TEMP/tools/bin/uv"
"$uv" venv --python /usr/bin/python3.12 "$RUNNER_TEMP/buzzer"
source "$RUNNER_TEMP/buzzer/bin/activate"
"$uv" pip install -r backend/requirements.txt -r tests/integration/requirements.txt
wait "$mysql_pid"
wait_for_setup redis
timeout 10 bash -c 'until docker exec test-redis redis-cli ping | grep -qx PONG; do sleep 0.1; done'

# Migration cases exclusively use their own randomly named databases.
args=(-q -o log_cli=false --durations=10 --shard "$1")
(cd tests/integration && pytest "${args[@]}" test_t4_migration.py) &
migration_pid=$!
(cd backend && exec python ../scripts/ci_backend.py) >"$RUNNER_TEMP/backend.log" 2>&1 &
backend_pid=$!
trap 'kill "$backend_pid" 2>/dev/null || true' EXIT
status=0
(cd tests/integration && pytest "${args[@]}" --ignore=test_t4_migration.py --base-url http://127.0.0.1:8000) || status=$?
wait "$migration_pid" || status=$?
exit "$status"
