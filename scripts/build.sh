#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "${ROOT_DIR}"

STRANDS_PY_DIR="${ROOT_DIR}/backend/layers/strands/python"
rm -rf "${STRANDS_PY_DIR}"
mkdir -p "${STRANDS_PY_DIR}"

python3 -m pip install \
  --platform manylinux2014_x86_64 \
  --platform manylinux_2_17_x86_64 \
  --implementation cp \
  --python-version 3.12 \
  --only-binary=:all: \
  --no-deps \
  --target "${STRANDS_PY_DIR}" \
  -r backend/layers/strands/requirements-linux.txt

sam validate --lint
sam build
