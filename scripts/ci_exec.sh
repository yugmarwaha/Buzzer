#!/usr/bin/env bash
# BUZZER_TEST_COMPOSE adapter for hosted runners. The test helpers use only
# "exec -T [-e NAME=value ...] service command ..." with an optional stdin.
set -eu
[[ ${RUNNER_ENVIRONMENT:-} == github-hosted && $1 == exec && $2 == -T ]]
shift 2
while [[ $1 == -e ]]; do
    export "${2?}"
    shift 2
done
service=$1
shift
case "$service" in
    mysql) exec "$@" ;;
    redis) exec docker exec -i test-redis "$@" ;;
    backend) cd backend && exec "$@" ;;
    *) exit 2 ;;
esac
