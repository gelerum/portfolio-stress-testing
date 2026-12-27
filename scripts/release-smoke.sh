#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

project="ts-smoke-$$-${RANDOM}"
compose=(docker compose --env-file /dev/null -f compose.smoke.yaml -p "$project")
cleanup() { "${compose[@]}" down --volumes --remove-orphans --rmi local >&2; }
trap cleanup EXIT

"${compose[@]}" up -d --wait --wait-timeout 60 results-db
"${compose[@]}" run --rm --build --no-deps test
