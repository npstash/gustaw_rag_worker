#!/usr/bin/env bash
# Project launcher. Runtime, pip cache, test caches, and artifacts stay in this project.
set -uo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$PROJECT_DIR" || exit 1
VENV_DIR="$PROJECT_DIR/.venv"
ASSETS_DIR="$PROJECT_DIR/.local_assets"
mkdir -p "$ASSETS_DIR/pip-cache" "$ASSETS_DIR/junit" "$ASSETS_DIR/tmp"

PYTHON="${PYTHON:-python3.12}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
    PYTHON=python3
fi

if [[ ! -x "$VENV_DIR/bin/python" ]]; then
    "$PYTHON" -m venv "$VENV_DIR" || exit $?
fi

RUNTIME="$VENV_DIR/bin/python"
export PIP_CACHE_DIR="$ASSETS_DIR/pip-cache"
export TMPDIR="$ASSETS_DIR/tmp"
"$RUNTIME" -c 'import pathlib, sys, sysconfig; pathlib.Path(sysconfig.get_paths()["purelib"], "local-assets-pycache.pth").write_text(f"import sys; sys.pycache_prefix = {sys.argv[1]!r}\n")' "$ASSETS_DIR/pycache" || exit $?

if ! cmp -s "$PROJECT_DIR/requirements.txt" "$VENV_DIR/requirements.txt"; then
    "$RUNTIME" -m pip install --quiet -r "$PROJECT_DIR/requirements.txt" || exit $?
    cp "$PROJECT_DIR/requirements.txt" "$VENV_DIR/requirements.txt"
fi

if [[ "${1:-}" == "test" ]]; then
    shift
    if ! cmp -s "$PROJECT_DIR/requirements-dev.txt" "$VENV_DIR/requirements-dev.txt"; then
        "$RUNTIME" -m pip install --quiet -r "$PROJECT_DIR/requirements-dev.txt" || exit $?
        cp "$PROJECT_DIR/requirements-dev.txt" "$VENV_DIR/requirements-dev.txt"
    fi

    if ! command -v borg >/dev/null && [[ ! -d "$ASSETS_DIR/borg-runtime/root/usr/lib/python3/dist-packages/borg" ]]; then
        mkdir -p "$ASSETS_DIR/borg-runtime/root" || exit 1
        (cd "$ASSETS_DIR/borg-runtime" && apt-get download borgbackup python3-msgpack python3-packaging && for package in ./*.deb; do dpkg-deb -x "$package" root || exit 1; done) || exit 1
    fi
    overall_status=0
    for phase in static unit functional qas; do
        echo "=== $phase tests ==="
        "$RUNTIME" -m pytest "$PROJECT_DIR/tests/$phase" \
            --junitxml "$ASSETS_DIR/junit/$phase.xml" "$@"
        phase_status=$?
        # pytest uses exit code 5 when a phase has no tests; keep that phase visibly incomplete.
        if [[ "$phase_status" -ne 0 ]]; then
            overall_status=1
        fi
    done
    exit "$overall_status"
fi

exec "$RUNTIME" -m gustaw_rag_worker "$@"
