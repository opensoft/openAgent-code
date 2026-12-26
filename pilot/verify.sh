#!/usr/bin/env bash
# All processes share only the disposable database's loopback interface.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-matrix}
[[ "$mode" == matrix || "$mode" == interrupt ]]
image=$(cat .venv/pilot-build/image.id)
[[ "$image" =~ ^sha256:[0-9a-f]{64}$ ]]
[[ $(docker image inspect --format '{{.Config.User}}' "$image") == 10001:10001 ]]
work=$(mktemp -d "$PWD/.venv/isolated-pilot.XXXXXXXX")
pg= server=
cleanup() {
  for id in "$server" "$pg"; do
    if [[ "$id" =~ ^[0-9a-f]{64}$ ]]; then docker rm -f "$id" >/dev/null 2>&1 || true; fi
  done
  if [[ "$(realpath "$work")" == "$PWD"/.venv/isolated-pilot.???????? ]]; then rm -rf -- "$work"; fi
}
trap cleanup EXIT
pg=$(docker run -d --rm --pull=never --network none --tmpfs /var/lib/postgresql/data:rw,size=256m \
  -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=openagent_test \
  postgres:17.12-bookworm -c listen_addresses=127.0.0.1)
for attempt in {1..60}; do
  if docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d openagent_test >/dev/null; then break; fi
  sleep .25
done
docker exec "$pg" pg_isready -h 127.0.0.1 -U postgres -d openagent_test
run=(docker run --rm --pull=never --network "container:$pg" --read-only --cap-drop ALL
     --security-opt=no-new-privileges --tmpfs /tmp:rw,nosuid,size=32m)
lab=("${run[@]}" --user "$(id -u):$(id -g)" -v "$work:/lab" -v "$PWD/pilot/tests:/checks:ro" --entrypoint python "$image")
"${lab[@]}" /checks/lab.py
"${lab[@]}" /checks/test_contracts.py -v
for pass in 1 2; do
  "${run[@]}" -v "$work/offline:/run/openagent:ro" "$image" migrate
done
server=$("${run[@]}" -d -v "$work/service:/run/openagent:ro" "$image" serve)
if ! "${lab[@]}" /checks/integration.py "$mode"; then
  docker logs --tail 18 "$server" || true
  exit 1
fi
echo "Isolated pilot verified for $image"
