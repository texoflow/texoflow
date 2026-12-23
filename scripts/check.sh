#!/usr/bin/env bash
# Run every check Texo Flow requires before a phase exit or a release.
# Runs all steps, prints a summary, and exits non-zero if any step failed.
#
#   bash scripts/check.sh            # everything
#   SKIP_FRONTEND=1 bash scripts/check.sh
#   RELEASE=1 bash scripts/check.sh      # before building a release: reinstall the frontend
#   SKIP_E2E=1 bash scripts/check.sh     # without the browser tests
#   SKIP_AUDIT=1 bash scripts/check.sh   # offline: skip pip-audit and npm audit

set -u
cd "$(dirname "$0")/.." || exit 2
. scripts/_uv.sh

results=()
failed=0

step() {
  local name="$1"; shift
  printf '\n== %s\n' "$name"
  if "$@"; then
    results+=("pass  $name")
  else
    results+=("FAIL  $name")
    if [ -n "${GITHUB_ACTIONS:-}" ]; then echo "::error::failed: $name"; fi
    failed=1
  fi
}

pip_audit() {
  local req
  req="$(mktemp)"
  "$UV" export --frozen --all-extras --format requirements-txt --no-emit-project --quiet -o "$req" \
    && "$UV" run pip-audit --strict --disable-pip --require-hashes -r "$req"
  local status=$?
  rm -f "$req"
  return $status
}

frontend() { (cd frontend && "$@"); }

step "uv lock is current"        "$UV" lock --check
step "ruff check"                "$UV" run ruff check .
step "ruff format --check"       "$UV" run ruff format --check .
step "mypy (strict, src/)"       "$UV" run mypy

if [ -z "${SKIP_FRONTEND:-}" ]; then
  # The bundle ships in the wheel, so it is built from exactly what the lock file names. No
  # package that is needed runs an install script. RELEASE=1 always installs afresh.
  if [ -n "${RELEASE:-}" ] || ! [ frontend/node_modules/.package-lock.json -nt frontend/package-lock.json ]; then
    step "npm ci"                frontend npm ci --ignore-scripts --no-audit --no-fund
  fi
  step "frontend lint"           frontend npm run --silent lint
  step "frontend typecheck"      frontend npm run --silent typecheck
  step "frontend build"          frontend npm run --silent build
fi

step "pytest + coverage"         "$UV" run python -m pytest -q --cov --cov-report=term -m "not live and not e2e"

if [ -z "${SKIP_E2E:-}" ] && [ -z "${SKIP_FRONTEND:-}" ]; then
  step "e2e (Playwright)"        "$UV" run python -m pytest -q -m e2e tests/e2e
fi

step "bandit"                    "$UV" run bandit -q -c pyproject.toml -r src

if [ -z "${SKIP_AUDIT:-}" ]; then
  step "pip-audit (uv.lock)"     pip_audit
  [ -z "${SKIP_FRONTEND:-}" ] && step "npm audit (high+)" frontend npm audit --audit-level=high
fi

printf '\n== Summary\n'
printf '%s\n' "${results[@]}"
if [ "$failed" -ne 0 ]; then
  printf '\ncheck.sh: at least one step failed.\n'
  exit 1
fi
printf '\ncheck.sh: all steps passed.\n'
