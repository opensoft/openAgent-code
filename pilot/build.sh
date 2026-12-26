#!/usr/bin/env bash
# From a prepared Linux checkout. No registry push and no running service.
set -euo pipefail
cd "$(dirname "$0")/.."
umask 022
wheel=../.venv/releases/v0.1.0-rc.1/openagent-0.1.0rc1-py3-none-any.whl
echo "60f3a71b2f65b67e1449e6c0ae145093dfd35a8218e9f2c00d79d9b6a49d4105  $wheel" | sha256sum -c -
[[ -d .venv/pilot-wheelhouse ]]
out="$PWD/.venv/pilot-build"
mkdir -p "$out"
ctx=$(mktemp -d "$out/build.XXXXXXXX")
[[ "$ctx" == "$out"/build.???????? ]]
trap 'rm -rf -- "$ctx"' EXIT
mkdir "$ctx/src" "$ctx/image" "$ctx/image/wheels"
cp -R pilot/openagent_pilot pilot/pyproject.toml LICENSE "$ctx/src/"
cp .venv/pilot-wheelhouse/*.whl "$ctx/image/wheels/"
if compgen -G "$ctx/image/wheels/openagent*.whl" >/dev/null; then
  echo "Unexpected project wheel in dependency cache" >&2
  exit 1
fi
cp "$wheel" "$ctx/image/wheels/"
cp pilot/Dockerfile "$ctx/image/"
cp pilot/requirements.txt "$ctx/image/candidate.txt"
# Only the pinned runtime dependency closure. pip verifies hashes and dependencies.
grep -ivE '^(pytest|iniconfig|pluggy|Pygments)==' requirements.txt > "$ctx/image/requirements.txt"
(
  cd "$ctx/src"
  export PYTHONDONTWRITEBYTECODE=1 SOURCE_DATE_EPOCH=1798329600
  python3 -c 'import setuptools, setuptools.build_meta as b; assert setuptools.__version__=="78.1.1"; b.build_wheel("../image/wheels")'
)
docker build --network=none --pull=false --iidfile "$ctx/image.id" -f "$ctx/image/Dockerfile" "$ctx/image"
cp "$ctx/image/wheels"/openagent_pilot-*.whl "$out/"
cp "$ctx/image.id" "$out/image.id"
cat "$out/image.id"
echo
