#!/usr/bin/env bash
# 本地一键检查（Linux / macOS / Git Bash）。
# 用法：scripts/check.sh [check|test|fmt|lint]
set -euo pipefail

cd "$(dirname "$0")/.."

PY="${PYTHON:-python}"

run_lint() {
    echo "== ruff check =="
    "$PY" -m ruff check .
}

run_test() {
    echo "== pytest =="
    "$PY" -m pytest tests
}

run_fmt() {
    echo "== ruff format =="
    "$PY" -m ruff format .
}

case "${1:-check}" in
    check) run_lint; run_test ;;
    lint) run_lint ;;
    test) run_test ;;
    fmt) run_fmt ;;
    *) echo "usage: $0 [check|test|fmt|lint]" >&2; exit 2 ;;
esac
