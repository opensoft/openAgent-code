#!/usr/bin/env bash
# Online dependency preparation only. Test containers do not contact registries.
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p .venv/isolated .venv/js
cp tests/package.json tests/package-lock.json .venv/js/
npm ci --prefix .venv/js --ignore-scripts --no-audit --no-fund
docker run --pull=never --rm --user "$(id -u):$(id -g)" \
  -v "$PWD/requirements.lock:/requirements.lock:ro" -v "$PWD/.venv/isolated:/deps" \
  python:3.12-slim-bookworm python -m pip --disable-pip-version-check install \
  --no-cache-dir --only-binary=:all: --require-hashes --upgrade -r /requirements.lock --target /deps
