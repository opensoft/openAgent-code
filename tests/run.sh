#!/usr/bin/env bash
# Isolated test namespace. No published ports, host services or persistent DB volume.
set -euo pipefail
cd "$(dirname "$0")/.."
: "${AGENTTOWER_SRC:?point to the pinned AgentTower src directory}"
PLAYWRIGHT_IMAGE=${PLAYWRIGHT_IMAGE:-mcr.microsoft.com/playwright:v1.62.0-noble}
JS_DEPS=${JS_DEPS:-"$PWD/.venv/js/node_modules"}
src=${OPENAGENT_TEST_SRC:-"$PWD/src"}
[[ "$src" = /* && -f "$src/openagent/schema.sql" && -f "$src/openagent/web/index.html" ]]
[[ -d .venv/isolated/psycopg ]]
[[ -d "$AGENTTOWER_SRC/agenttower" ]]
# Refuse an AgentTower checkout that is not the tested revision README.md names.
AGENTTOWER_COMMIT=8a27d21613fc127681d4c5aa2c5b063618276545
tower_head=$(git -C "$AGENTTOWER_SRC" rev-parse HEAD 2>/dev/null) || tower_head=
if [[ "$tower_head" != "$AGENTTOWER_COMMIT" ]]; then
  echo "tests/run.sh: AgentTower is at ${tower_head:-no git commit}; the tested revision is $AGENTTOWER_COMMIT" >&2
  exit 1
fi
if [[ -n "$(git -C "$AGENTTOWER_SRC" status --porcelain --untracked-files=no)" ]]; then
  echo "tests/run.sh: the AgentTower checkout has modified tracked files" >&2
  exit 1
fi
[[ -d "$JS_DEPS/playwright" ]]
pg=$(docker run -d --rm --pull=never --network none --tmpfs /var/lib/postgresql/data:rw,size=256m \
  -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=openagent_test \
  postgres:17.12-bookworm -c listen_addresses=127.0.0.1)
trap 'docker rm -f "$pg" >/dev/null 2>&1 || true' EXIT
for attempt in {1..40}; do
  if docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d openagent_test >/dev/null; then break; fi
  sleep .25
done
docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d openagent_test
isolated() {
docker run --rm --pull=never --network "container:$pg" --user "$(id -u):$(id -g)" \
  -e OPENAGENT_TEST_ISOLATED=1 -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 -e NODE_PATH=/js -e PYTHONPATH=/deps:/tower:/app/src \
  -v "$PWD/.venv/isolated:/deps:ro" -v "$src:/app/src:ro" -v "$PWD/tests:/app/tests:ro" \
  -v "$AGENTTOWER_SRC:/tower:ro" -v "$JS_DEPS:/js:ro" -w /app "$PLAYWRIGHT_IMAGE" \
  python3 "$@"
}
isolated -m pytest -p no:cacheprovider -q tests "$@"
docker exec "$pg" createdb -U postgres oa_snapshot
isolated tests/recovery.py seed
docker exec "$pg" createdb -U postgres oa_restored
docker exec "$pg" pg_dump -U postgres -Fc oa_snapshot | docker exec -i "$pg" pg_restore -U postgres --exit-on-error -d oa_restored
isolated tests/recovery.py restore
