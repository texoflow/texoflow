#!/usr/bin/env bash
# Claude Code Stop hook: keep working until lint and tests pass (exit 2 sends Claude back).
cd "$(dirname "$0")/.." || exit 2
. scripts/_uv.sh
"$UV" run ruff check . 1>&2 && "$UV" run python -m pytest -q -x -p no:cacheprovider --no-cov 1>&2 || exit 2
